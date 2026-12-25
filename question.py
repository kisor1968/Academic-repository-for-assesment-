"""
Departmental Repository, Assessment & Grading Portal  (single-file edition)

Streamlit Community Cloud: set "Main file path" to question.py and add requirements.txt (+ packages.txt).

Roles: students (no login) / teachers (department-scoped, password) / admin.
First run prints a one-time `admin` password in the server log - sign in, change it, then
create teacher accounts from the Admin Console.

NOTE: data is saved in ./data . On Streamlit Community Cloud this folder is wiped on every
restart - use a server with a persistent disk (or an external database) for real use.
"""
import streamlit as st

st.set_page_config(page_title="Departmental Assessment Portal", page_icon="🎓", layout="centered")

import csv
import gzip
import hashlib
import hmac
import inspect
import io
import json
import mimetypes
import os
import platform
import random
import re
import secrets
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from functools import wraps
from pathlib import Path
from urllib.parse import quote
import base64
from html import escape as html_escape
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import pandas as pd
import requests
import streamlit.components.v1 as components

try:                                   # Lab attendance lives in its own file (lab_attendance.py)
    import lab_attendance as _lab
except Exception as _e:                # missing package/file: only the Lab page is affected
    _lab = None
    _lab_import_error = str(_e)

try:                                   # Faculty Profile lives in its own file (faculty_profile.py)
    import faculty_profile as _fp
except Exception as _e:                # missing package/file: only the Faculty Profile page is affected
    _fp = None
    _fp_import_error = str(_e)

ss = st.session_state


# ======================================================================
# CONFIG — Central settings. Edit DEPARTMENTS / INSTITUTION_NAME / GRADE_SCALE to suit your college.
# ======================================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTAL_DATA_DIR", BASE_DIR / "data"))
AUTH_DIR = DATA_DIR / "auth"

DEFAULT_LANGUAGE = "en"          # "en" or "bn" - language shown first

LOGO_FILES = ["pjc_logo.jpg", "pjc_logo.jpeg", "pjc_logo.png"]   # optional: put the college logo next to question.py
COPYRIGHT_YEAR = 2026
DEVELOPER_NAME = "Dr. Kisor Mukhopadhyay"
DEVELOPER_ROLE = "Associate Professor, Department of Physics"

INSTITUTION_NAME = "Prabhu Jagatbandhu College"
INSTITUTION_ADDRESS = "Jhorehat, Andul-Mouri, Howrah, West Bengal - 711302"

DEPARTMENTS = [
    "Bengali", "English", "Philosophy", "Political Science", "History", "Geography",
    "Sanskrit", "Economics", "Sociology", "Education", "Physical Education", "Physics", "Chemistry",
    "Mathematics", "Electronics", "Computer Science", "Botany", "Zoology",
    "Food & Nutrition", "Commerce", "Library Science",
]

QUESTION_TYPES = {
    "mcq": "Multiple Choice (MCQ)",
    "short": "Short Answer",
    "long": "Long Answer / Descriptive",
    "code": "Programming / Code",
}
DEFAULT_MARKS = {"mcq": 1.0, "short": 2.0, "long": 5.0, "code": 10.0}

# Study materials / syllabus (stored per department, in one sub-folder per category)
MATERIAL_CATEGORIES = {
    "syllabus": "Syllabus",
    "notes": "Lecture Notes",
    "pyq": "Previous Year Questions",
    "assignment": "Assignments / Question Banks",
    "videos": "Videos",
    "reference": "Reference Books & Other",
}
MATERIAL_EXTS = ["pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "txt", "png", "jpg", "jpeg", "zip"]
MAX_MATERIAL_MB = 25

# Chapter search, Vision OCR & AI study guide settings (OpenRouter + Gemini)
GEMINI_DEFAULT_MODEL = "gemini-2.5-flash"
GEMINI_FALLBACK_MODELS = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
OPENROUTER_FREE_MODELS = [
    "openrouter/free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-super-vl:free",
]
OPENROUTER_FREE_VISION_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "openrouter/free",
]
MAX_PAGE_INDEX_CHARS = 8000
MAX_SECTION_CHARS = 24000
GUIDE_COOLDOWN_SEC = 15

# Departmental library (accession, circulation, fines)
LIBRARY_CATEGORIES = [
    "Textbook", "Reference", "Journal", "Magazine", "Thesis / Dissertation",
    "Question Bank", "General", "Other",
]
DEFAULT_LIBRARY_SETTINGS = {
    "loan_days": 14,
    "max_books_per_member": 3,
    "fine_per_day": 2.0,          # INR per day overdue
    "renewal_limit": 1,
    "currency": "₹",
    "accession_prefix": "",       # empty → use department slug upper, e.g. PHY-
}

LIBRARY_DOC_TYPES = [
    "Accession Register",
    "Issue / Return Register",
    "Fine Register",
    "Stock Verification",
    "Book Plate / Label Photo",
    "Other",
]
LIBRARY_DOC_EXTS = ["pdf", "png", "jpg", "jpeg", "webp"]
MAX_LIBRARY_DOC_MB = 25
# Tests, timing, student login, backups
TIMEZONE = "Asia/Kolkata"                         # all dates/times are shown and compared in this zone
LATE_GRACE_SECONDS = 120                          # a submission this long after the deadline is still "on time"
PIN_ITERATIONS = 100_000                          # PBKDF2 rounds for 6-digit student PINs (lockouts do the rest)
STUDENT_SESSION_HOURS = 3
BACKUP_EVERY_HOURS = 24                           # automatic backup if the newest one is older than this
KEEP_BACKUPS = 15
SUPABASE_DB_LIMIT_MB = 500                        # Supabase Free plan figures (change them if you upgrade)
SUPABASE_FILE_LIMIT_MB = 1024
SECOND_STORE_FREE_GB = 10                        # free storage of Backblaze B2 / Cloudflare R2

SEMESTERS = ["General"] + [str(i) for i in range(1, 9)]

DOC_EXTS = ["pdf", "png", "jpg", "jpeg"]      # descriptive answer scripts / output screenshots
CODE_EXTS = ["py", "txt"]                      # code files / editor output
MAX_UPLOAD_MB = 10

PASS_PERCENT = 40.0
GRADE_SCALE = [  # (minimum %, grade, description)
    (90, "O", "Outstanding"), (80, "A+", "Excellent"), (70, "A", "Very Good"),
    (60, "B+", "Good"), (50, "B", "Above Average"), (40, "C", "Pass"), (0, "F", "Fail"),
]

# Security
PBKDF2_ITERATIONS = 600_000
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 5
SESSION_TIMEOUT_MIN = 30
MIN_PASSWORD_LEN = 10


# ======================================================================
# TRANSLATIONS_BN — Bengali wording for the portal. Edit freely - keys are the exact English texts used in the code.
# ======================================================================
BN = {
    "Choose your language — English or বাংলা — at the top of this panel.": "এই প্যানেলের উপরে ভাষা বেছে নিন — English বা বাংলা।",
    "On **Home**, select your department and press **Enter Student Portal**.": "**হোম** পাতায় আপনার বিভাগ বেছে নিয়ে **শিক্ষার্থী পোর্টালে প্রবেশ করুন** চাপুন।",
    "Sign in with the roll number and PIN given by your teacher. If no class list exists yet, just type your name and roll number.": "শিক্ষকের দেওয়া রোল নম্বর ও পিন দিয়ে লগইন করুন। ক্লাসের তালিকা না থাকলে শুধু নিজের নাম ও রোল নম্বর লিখুন।",
    "Open **Take Assessment**, choose a test and press **Start test**. For timed tests the clock starts at once — do not refresh the page.": "**মূল্যায়নে অংশ নিন** খুলে একটি পরীক্ষা বেছে **পরীক্ষা শুরু করুন** চাপুন। সময়সীমার পরীক্ষায় ঘড়ি সঙ্গে সঙ্গে চালু হয় — পাতা রিফ্রেশ করবেন না।",
    "Answer every question. Upload your handwritten pages or code file where asked, then press **Review My Answers**.": "সব প্রশ্নের উত্তর দিন। যেখানে বলা আছে সেখানে হাতে লেখা পাতা বা কোড ফাইল আপলোড করুন, তারপর **আমার উত্তর দেখুন** চাপুন।",
    "Check your answers, edit anything you want, tick the confirmation box and press **Final Submit**. Save your Submission ID and PIN if they are shown.": "উত্তর দেখে নিন, প্রয়োজনে বদলান, নিশ্চিতকরণের ঘরে টিক দিয়ে **চূড়ান্ত জমা দিন** চাপুন। জমার আইডি ও পিন দেখানো হলে সেটি লিখে রাখুন।",
    "When your teacher finishes marking, open **My Report Card** to see your marks and download your report card.": "শিক্ষক নম্বর দেওয়া শেষ করলে **আমার রিপোর্ট কার্ড** খুলে নম্বর দেখুন ও রিপোর্ট কার্ড ডাউনলোড করুন।",
    "Open **Study Materials** any time to download your department's syllabus, notes and question papers.": "**অধ্যয়ন সামগ্রী** পাতা থেকে যেকোনো সময় আপনার বিভাগের সিলেবাস, নোট ও প্রশ্নপত্র ডাউনলোড করুন।",
    "Select your department on **Home**, open **Faculty Login** and sign in with the username and temporary password from the administrator. Choose a new password when asked.": "**হোম** পাতায় আপনার বিভাগ বেছে **শিক্ষক লগইন** খুলুন এবং অ্যাডমিনিস্ট্রেটরের দেওয়া ইউজারনেম ও অস্থায়ী পাসওয়ার্ড দিয়ে লগইন করুন। বলা হলে নতুন পাসওয়ার্ড দিন।",
    "**Question Creator:** add questions with a number, marks, type and answer key — or import them from a PDF.": "**প্রশ্ন তৈরি:** নম্বর, পূর্ণমান, ধরন ও সঠিক উত্তর দিয়ে প্রশ্ন যোগ করুন — অথবা PDF থেকে আমদানি করুন।",
    "**Students:** import your class list (CSV) and download the PIN sheet — PINs are shown only once.": "**শিক্ষার্থী:** ক্লাসের তালিকা (CSV) আমদানি করুন এবং পিন তালিকা ডাউনলোড করুন — পিন শুধু একবারই দেখানো হয়।",
    "**Upload Materials:** put the syllabus, notes and question papers in your department's folders.": "**সামগ্রী আপলোড:** আপনার বিভাগের ফোল্ডারে সিলেবাস, নোট ও প্রশ্নপত্র রাখুন।",
    "**Evaluation:** open each submission, give marks and remarks to written and code answers, then press **Finalise** to create the report card.": "**মূল্যায়ন:** প্রতিটি জমা খুলে লিখিত ও কোড উত্তরে নম্বর ও মন্তব্য দিন, তারপর রিপোর্ট কার্ড তৈরি করতে **চূড়ান্ত করুন** চাপুন।",
    "**Analytics:** see averages, score distribution, weak questions and test comparison, and download the results as CSV.": "**বিশ্লেষণ:** গড়, নম্বর বণ্টন, দুর্বল প্রশ্ন ও পরীক্ষার তুলনা দেখুন এবং ফলাফল CSV হিসেবে ডাউনলোড করুন।",
    "Sign out from **Account** when you finish, especially on a shared computer.": "কাজ শেষে, বিশেষ করে সবার ব্যবহারের কম্পিউটারে, **অ্যাকাউন্ট** থেকে লগ আউট করুন।",
    "Open **Faculty Login** and sign in as `admin`; set a new permanent password.": "**শিক্ষক লগইন** খুলে `admin` হিসেবে লগইন করুন এবং একটি নতুন স্থায়ী পাসওয়ার্ড দিন।",
    "In **Admin Console → Faculty Accounts**, choose a department first, then create each teacher's username and temporary password.": "**অ্যাডমিন কনসোল → শিক্ষক অ্যাকাউন্ট**-এ আগে বিভাগ বেছে নিন, তারপর প্রতিটি শিক্ষকের ইউজারনেম ও অস্থায়ী পাসওয়ার্ড তৈরি করুন।",
    "Use **Reset password** if a teacher forgets theirs, and **Delete account** when someone leaves.": "কোনো শিক্ষক পাসওয়ার্ড ভুলে গেলে **পাসওয়ার্ড রিসেট করুন**, কেউ চলে গেলে **অ্যাকাউন্ট মুছুন** ব্যবহার করুন।",
    "In **Storage & Backup**, press **Test connection** after any setup change and **Back up now** before big changes. Restore only when really needed.": "**সংরক্ষণ ও ব্যাকআপ**-এ সেটআপ বদলালে **সংযোগ পরীক্ষা** এবং বড় পরিবর্তনের আগে **এখনই ব্যাকআপ নিন** চাপুন। সত্যিই দরকার হলে তবেই পুনরুদ্ধার করুন।",
    "Check the **Audit Log** now and then for failed sign-ins and other security events.": "ব্যর্থ লগইন ও অন্যান্য নিরাপত্তা ঘটনার জন্য মাঝে মাঝে **অডিট লগ** দেখুন।",
    "Remove inappropriate entries from **Reviews**.": "**রিভিউ** পাতা থেকে অনুপযুক্ত মন্তব্য মুছে দিন।",
    "🎓 Students": "🎓 শিক্ষার্থী",
    "👨‍🏫 Teachers": "👨‍🏫 শিক্ষক",
    "🛡️ Administrators": "🛡️ অ্যাডমিনিস্ট্রেটর",
    "I forgot my PIN. What should I do?": "আমি পিন ভুলে গেছি। কী করব?",
    "Ask your teacher to open **Students**, select your name and press **Generate new PIN**. Your old PIN stops working.": "শিক্ষককে **শিক্ষার্থী** পাতায় আপনার নাম বেছে **নতুন পিন তৈরি করুন** চাপতে বলুন। পুরনো পিন আর কাজ করবে না।",
    "What happens if I refresh the page during a test?": "পরীক্ষার সময় পাতা রিফ্রেশ করলে কী হয়?",
    "Answers you have not submitted are lost, but the test clock keeps running. Sign in again and press **Resume test**. Avoid refreshing and keep your internet on.": "জমা না দেওয়া উত্তর হারিয়ে যায়, কিন্তু পরীক্ষার ঘড়ি চলতে থাকে। আবার লগইন করে **পরীক্ষা চালিয়ে যান** চাপুন। রিফ্রেশ করবেন না এবং ইন্টারনেট চালু রাখুন।",
    "What if the time ends while I am writing?": "লেখার সময় সময় শেষ হয়ে গেলে কী হবে?",
    "Your answers are submitted automatically and marked as auto-submitted. If the page could not react immediately, the submission is also marked late and your teacher decides what to do.": "আপনার উত্তর নিজে থেকেই জমা হয়ে যায় এবং স্বয়ংক্রিয় জমা হিসেবে চিহ্নিত হয়। পাতা সঙ্গে সঙ্গে সাড়া না দিতে পারলে জমাটি দেরিতে জমা হিসেবেও চিহ্নিত হয় এবং শিক্ষক সিদ্ধান্ত নেন।",
    "Can I take a test twice?": "আমি কি একই পরীক্ষা দুবার দিতে পারি?",
    "No — each test allows one attempt per student. If something went wrong, ask your teacher; they can remove your submission so you can try again.": "না — প্রতিটি পরীক্ষায় একজন শিক্ষার্থী একবারই অংশ নিতে পারে। কিছু গোলমাল হলে শিক্ষককে জানান; তিনি আপনার জমা সরিয়ে দিলে আবার চেষ্টা করতে পারবেন।",
    "Why can't I see the test I am looking for?": "আমি যে পরীক্ষা খুঁজছি সেটি দেখতে পাচ্ছি না কেন?",
    "A test appears only after the teacher publishes it. It can also be **not open yet** or **closed** — the dates are shown on the test card (Indian time).": "শিক্ষক প্রকাশ করলে তবেই পরীক্ষা দেখা যায়। সেটি **এখনও শুরু হয়নি** বা **বন্ধ** হয়ে থাকতেও পারে — তারিখগুলো পরীক্ষার কার্ডে (ভারতীয় সময়ে) দেওয়া থাকে।",
    "Where can I find my marks and report card?": "আমার নম্বর ও রিপোর্ট কার্ড কোথায় পাব?",
    "Under **My Report Card**, after your teacher has finalised the evaluation. Until then it shows that evaluation is pending.": "শিক্ষক মূল্যায়ন চূড়ান্ত করার পর **আমার রিপোর্ট কার্ড** পাতায়। তার আগে সেখানে দেখানো হয় যে মূল্যায়ন বাকি আছে।",
    "My name is in Bengali. Which report card should I download?": "আমার নাম বাংলায়। কোন রিপোর্ট কার্ড ডাউনলোড করব?",
    "Use the **Printable report card (HTML)**: open it and choose Print → Save as PDF. It shows Bengali letters correctly; the plain PDF may not.": "**ছাপার উপযোগী রিপোর্ট কার্ড (HTML)** নিন: খুলে Print → Save as PDF বেছে নিন। এতে বাংলা অক্ষর ঠিকভাবে দেখায়; সাধারণ PDF-এ ঠিক না-ও দেখাতে পারে।",
    "Which files can I upload with my answers?": "উত্তরের সঙ্গে কোন ধরনের ফাইল আপলোড করা যায়?",
    "Handwritten answers: PDF, PNG or JPG. Code: .py or .txt files. Each file can be up to 10 MB. Uploaded code is only stored for your teacher — it is never run.": "হাতে লেখা উত্তর: PDF, PNG বা JPG। কোড: .py বা .txt ফাইল। প্রতিটি ফাইল ১০ MB পর্যন্ত। আপলোড করা কোড শুধু শিক্ষকের জন্য রাখা হয় — কখনো চালানো হয় না।",
    "I cannot find my department's study materials.": "আমার বিভাগের অধ্যয়ন সামগ্রী খুঁজে পাচ্ছি না।",
    "Select the right department on **Home** first. Materials are kept separately for each department; if the folder is empty, your teacher has not uploaded anything yet.": "আগে **হোম** পাতায় সঠিক বিভাগ বেছে নিন। সামগ্রী প্রতিটি বিভাগের জন্য আলাদা রাখা হয়; ফোল্ডার ফাঁকা থাকলে শিক্ষক এখনও কিছু আপলোড করেননি।",
    "I forgot my password.": "আমি পাসওয়ার্ড ভুলে গেছি।",
    "Ask the administrator to reset it in **Admin Console → Faculty Accounts**. You will get a temporary password and must choose a new one at your next login.": "অ্যাডমিনিস্ট্রেটরকে **অ্যাডমিন কনসোল → শিক্ষক অ্যাকাউন্ট**-এ এটি রিসেট করতে বলুন। আপনি একটি অস্থায়ী পাসওয়ার্ড পাবেন এবং পরের লগইনে নতুন পাসওয়ার্ড দিতে হবে।",
    "How do I let a student retake a test?": "কোনো শিক্ষার্থীকে কীভাবে আবার পরীক্ষা দিতে দেব?",
    "Open **Evaluation**, choose the student's submission and use **Delete submission** in the danger zone. The student's attempt is cleared too, so they can start again.": "**মূল্যায়ন** খুলে শিক্ষার্থীর জমা বেছে নিন এবং বিপজ্জনক অংশের **জমা মুছুন** ব্যবহার করুন। শিক্ষার্থীর প্রচেষ্টাও মুছে যায়, তাই সে আবার শুরু করতে পারবে।",
    "How do I switch student login on or off?": "শিক্ষার্থী লগইন কীভাবে চালু বা বন্ধ করব?",
    "Import a class list in **Students** to switch roll-number + PIN login on. Removing the whole roster switches back to anonymous mode, where students type their own name and roll.": "**শিক্ষার্থী** পাতায় ক্লাসের তালিকা আমদানি করলে রোল নম্বর + পিন লগইন চালু হয়। পুরো তালিকা সরালে আবার বেনামি মোডে ফেরে, যেখানে শিক্ষার্থীরা নিজেরাই নাম ও রোল লিখবে।",
    "Does the time limit work without a class list?": "ক্লাসের তালিকা ছাড়া কি সময়সীমা কাজ করে?",
    "Not reliably: without a class list the clock starts in the student's browser and a refresh can restart it. Import a class list to enforce time limits.": "নির্ভরযোগ্যভাবে নয়: তালিকা ছাড়া ঘড়ি শিক্ষার্থীর ব্রাউজারে শুরু হয় এবং রিফ্রেশ করলে আবার শুরু হতে পারে। সময়সীমা কার্যকর করতে ক্লাসের তালিকা আমদানি করুন।",
    "What happens to submissions if I edit or delete a question or test?": "কোনো প্রশ্ন বা পরীক্ষা বদলালে বা মুছলে জমাগুলোর কী হয়?",
    "Nothing — every submission keeps its own copy of the paper, so marks and report cards stay correct.": "কিছুই হয় না — প্রতিটি জমা নিজের প্রশ্নপত্রের কপি রাখে, তাই নম্বর ও রিপোর্ট কার্ড ঠিক থাকে।",
    "Can I upload large video lectures?": "আমি কি বড় ভিডিও লেকচার আপলোড করতে পারি?",
    "Study materials accept PDF, Word, PowerPoint, Excel, text, images and ZIP up to 25 MB per file. For videos, upload a document that contains the link.": "অধ্যয়ন সামগ্রীতে প্রতি ফাইল ২৫ MB পর্যন্ত PDF, Word, PowerPoint, Excel, টেক্সট, ছবি ও ZIP নেওয়া হয়। ভিডিওর জন্য লিংকসহ একটি নথি আপলোড করুন।",
    "I forgot the admin password.": "আমি অ্যাডমিন পাসওয়ার্ড ভুলে গেছি।",
    "Put a new value for `ADMIN_RESET_PASSWORD` in Streamlit Secrets, save, and sign in with it; then choose a new password.": "Streamlit Secrets-এ `ADMIN_RESET_PASSWORD`-এর একটি নতুন মান দিয়ে সংরক্ষণ করুন এবং তা দিয়ে লগইন করুন; তারপর নতুন পাসওয়ার্ড দিন।",
    "Is the data safe? Where is it stored?": "তথ্য কি নিরাপদ? কোথায় সংরক্ষিত থাকে?",
    "Records and files are stored in your Supabase project. Passwords and PINs are stored in scrambled form, sign-ins are locked after repeated mistakes, and automatic backups are kept. Download a backup now and then for extra safety.": "তথ্য ও ফাইল আপনার Supabase প্রকল্পে সংরক্ষিত থাকে। পাসওয়ার্ড ও পিন গোপন রূপে রাখা হয়, বারবার ভুল করলে লগইন বন্ধ হয়ে যায় এবং স্বয়ংক্রিয় ব্যাকআপ রাখা হয়। বাড়তি নিরাপত্তার জন্য মাঝে মাঝে একটি ব্যাকআপ ডাউনলোড করুন।",
    "How do backups and restore work?": "ব্যাকআপ ও পুনরুদ্ধার কীভাবে কাজ করে?",
    "A backup is made automatically when the app is used and the last one is over 24 hours old; the latest 15 are kept. Restoring replaces all records with the backup (after taking a safety copy) and needs you to type RESTORE.": "অ্যাপ ব্যবহার হলে এবং শেষ ব্যাকআপ ২৪ ঘণ্টার বেশি পুরনো হলে নিজে থেকেই ব্যাকআপ নেওয়া হয়; সর্বশেষ ১৫টি রাখা হয়। পুনরুদ্ধার করলে (নিরাপত্তা-কপি নেওয়ার পর) সব তথ্য ব্যাকআপের তথ্য দিয়ে বদলে যায়, আর তার জন্য RESTORE লিখতে হয়।",
    "📖 How to use this portal — step by step": "📖 পোর্টাল ব্যবহারের ধাপে ধাপে নির্দেশিকা",
    "I am a…": "আমি একজন…",
    "Student": "শিক্ষার্থী",
    "Teacher": "শিক্ষক",
    "Administrator": "অ্যাডমিনিস্ট্রেটর",
    "Parent / Other": "অভিভাবক / অন্য",
    "More answers are in ❓ FAQ.": "আরও উত্তর ❓ প্রশ্নোত্তর (FAQ) পাতায়।",
    "❓ FAQ": "❓ প্রশ্নোত্তর (FAQ)",
    "⭐ Reviews": "⭐ রিভিউ",
    "❓ Frequently Asked Questions": "❓ সচরাচর জিজ্ঞাসিত প্রশ্ন (FAQ)",
    "Quick answers for students, teachers and administrators": "শিক্ষার্থী, শিক্ষক ও অ্যাডমিনিস্ট্রেটরদের জন্য দ্রুত উত্তর",
    "Search the questions": "প্রশ্ন খুঁজুন",
    "No question matches your search.": "আপনার খোঁজের সঙ্গে কোনো প্রশ্ন মেলেনি।",
    "Still stuck? Please ask your department teacher, or write a review with your question.": "তবুও সমস্যা থাকলে বিভাগের শিক্ষককে জিজ্ঞাসা করুন, অথবা প্রশ্নসহ একটি রিভিউ লিখুন।",
    "⭐ Reviews & Feedback": "⭐ রিভিউ ও মতামত",
    "Share your experience with the portal — your review helps us improve it": "পোর্টাল ব্যবহারের অভিজ্ঞতা জানান — আপনার রিভিউ আমাদের উন্নতি করতে সাহায্য করে",
    "Average rating": "গড় রেটিং",
    "Total reviews": "মোট রিভিউ",
    "No reviews yet — be the first to write one!": "এখনও কোনো রিভিউ নেই — প্রথম রিভিউটি আপনিই লিখুন!",
    "#### ✍️ Write a review": "#### ✍️ একটি রিভিউ লিখুন",
    "Your name (optional)": "আপনার নাম (ঐচ্ছিক)",
    "Department (optional)": "বিভাগ (ঐচ্ছিক)",
    "Not specified": "উল্লেখ নেই",
    "Your rating": "আপনার রেটিং",
    "Your review": "আপনার রিভিউ",
    "What worked well? What can be improved?": "কী ভালো লেগেছে? কী উন্নত করা যায়?",
    "📨 Submit review": "📨 রিভিউ জমা দিন",
    "Maximum 600 characters. Please be respectful — reviews are public.": "সর্বোচ্চ ৬০০টি অক্ষর। অনুগ্রহ করে ভদ্রভাবে লিখুন — রিভিউ সবার জন্য দৃশ্যমান।",
    "Please write a short comment (at least 5 characters).": "অনুগ্রহ করে একটি ছোট মন্তব্য লিখুন (কমপক্ষে ৫টি অক্ষর)।",
    "Please wait a few minutes before posting another review.": "আরেকটি রিভিউ দেওয়ার আগে কয়েক মিনিট অপেক্ষা করুন।",
    "Thank you! Your review has been added.": "ধন্যবাদ! আপনার রিভিউ যোগ হয়েছে।",
    "Anonymous": "বেনামি",
    "🗑️ Delete review": "🗑️ রিভিউ মুছুন",
    "Review deleted.": "রিভিউ মুছে ফেলা হয়েছে।",
    "Show more reviews": "আরও রিভিউ দেখান",
    "© {0} {1}. All rights reserved.": "© {0} {1}। সর্বস্বত্ব সংরক্ষিত।",
    "Developed and maintained by {0}, {1}.": "উন্নয়ন ও রক্ষণাবেক্ষণ: {0}, {1}।",
    "© {0} {1}": "© {0} {1}",
    "Dr. Kisor Mukhopadhyay": "ড. কিশোর মুখোপাধ্যায়",
    "Associate Professor, Department of Physics": "সহযোগী অধ্যাপক, পদার্থবিদ্যা বিভাগ",
    "🎓 Student Login": "🎓 শিক্ষার্থী লগইন",
    "Department of {0} — sign in with your roll number and PIN": "{0} বিভাগ — রোল নম্বর ও পিন দিয়ে লগইন করুন",
    "Your class teacher gives you a roll number and a 6-digit PIN. Ask them if you have forgotten the PIN.": "আপনার শিক্ষক আপনাকে একটি রোল নম্বর ও ৬ সংখ্যার পিন দেবেন। পিন ভুলে গেলে তাঁকে জানান।",
    "Department of {0} — choose a test to begin": "{0} বিভাগ — শুরু করতে একটি পরীক্ষা বেছে নিন",
    "**Name:** {0}  ·  **Roll No.:** {1}": "**নাম:** {0}  ·  **রোল নং:** {1}",
    "🔄 Back to the test list": "🔄 পরীক্ষার তালিকায় ফিরে যান",
    "{0} · Roll {1}": "{0} · রোল {1}",
    "PIN": "পিন",
    "🔓 Login": "🔓 লগইন",
    "Opens: {0}": "শুরু: {0}",
    "Closes: {0}": "শেষ: {0}",
    "No tests have been published for this department yet. Please check back later.": "এই বিভাগে এখনও কোনো পরীক্ষা প্রকাশিত হয়নি। পরে আবার দেখুন।",
    "Signed in as **{0}** (Roll {1})": "লগইন করেছেন: **{0}** (রোল {1})",
    "⏰ Your time for this test is over.": "⏰ এই পরীক্ষার জন্য আপনার সময় শেষ।",
    "Unanswered question(s): {0}. You may still submit, but unanswered questions get zero.": "উত্তর দেওয়া হয়নি: {0}। তবু জমা দিতে পারেন, কিন্তু উত্তর না দেওয়া প্রশ্নে শূন্য পাবেন।",
    "Your login session expired. Please sign in again — your answers are still here.": "আপনার লগইন সেশন শেষ হয়েছে। আবার লগইন করুন — আপনার উত্তরগুলো এখানেই আছে।",
    "A submission already exists for this roll number in this test. Please contact your faculty if this is a mistake.": "এই পরীক্ষায় এই রোল নম্বরে আগেই একটি জমা আছে। ভুল হয়ে থাকলে শিক্ষকের সঙ্গে যোগাযোগ করুন।",
    "⏰ Time was up, so your answers were submitted automatically.": "⏰ সময় শেষ হয়ে যাওয়ায় আপনার উত্তর স্বয়ংক্রিয়ভাবে জমা হয়েছে।",
    "⚠️ This submission arrived after the deadline and has been marked as late.": "⚠️ এই জমা শেষ সময়ের পরে এসেছে, তাই এটি দেরিতে জমা হিসেবে চিহ্নিত হয়েছে।",
    "🔍 Preview Material": "🔍 সামগ্রী প্রিভিউ দেখুন",
    "Your result will appear under **My Report Card** after your teacher finishes the evaluation.": "শিক্ষক মূল্যায়ন শেষ করলে আপনার ফলাফল **আমার রিপোর্ট কার্ড** পাতায় দেখা যাবে।",
    "Assessment: {0}": "মূল্যায়ন: {0}",
    "You have not submitted any test yet.": "আপনি এখনও কোনো পরীক্ষা জমা দেননি।",
    "Tests evaluated": "মূল্যায়িত পরীক্ষা",
    "Best score": "সর্বোচ্চ ফল",
    "Choose a report card": "একটি রিপোর্ট কার্ড বেছে নিন",
    "{0} question(s)": "{0}টি প্রশ্ন",
    "Total marks: {0:g}": "মোট নম্বর: {0:g}",
    "**Your progress across tests (%)**": "**বিভিন্ন পরীক্ষায় আপনার অগ্রগতি (%)**",
    "Time limit: {0} min": "সময়সীমা: {0} মিনিট",
    "✅ You have already submitted this test.": "✅ আপনি এই পরীক্ষা ইতিমধ্যে জমা দিয়েছেন।",
    "🕒 This test has not opened yet.": "🕒 এই পরীক্ষা এখনও শুরু হয়নি।",
    "🔒 This test is closed.": "🔒 এই পরীক্ষা বন্ধ হয়ে গেছে।",
    "▶️ Resume test": "▶️ পরীক্ষা চালিয়ে যান",
    "▶️ Start test": "▶️ পরীক্ষা শুরু করুন",
    "All dates and times are in {0}.": "সব তারিখ ও সময় {0} সময় অনুযায়ী।",
    "Test title": "পরীক্ষার নাম",
    "Instructions for students (optional)": "শিক্ষার্থীদের জন্য নির্দেশাবলি (ঐচ্ছিক)",
    "Questions in this test": "এই পরীক্ষার প্রশ্নসমূহ",
    "Set an opening time": "শুরুর সময় নির্ধারণ করুন",
    "Set a closing time": "শেষের সময় নির্ধারণ করুন",
    "Time limit in minutes (0 = no time limit)": "মিনিটে সময়সীমা (0 = সময়সীমা নেই)",
    "Shuffle the order of questions": "প্রশ্নের ক্রম এলোমেলো করুন",
    "Shuffle the options of MCQs": "MCQ-এর বিকল্পগুলো এলোমেলো করুন",
    "Publish (visible to students)": "প্রকাশ করুন (শিক্ষার্থীরা দেখতে পাবে)",
    "💾 Save test": "💾 পরীক্ষা সংরক্ষণ করুন",
    "🧪 Tests": "🧪 পরীক্ষা",
    "Department of {0} — schedule tests, set time limits and choose their questions": "{0} বিভাগ — পরীক্ষার সময়সূচি, সময়সীমা ও প্রশ্ন নির্ধারণ করুন",
    "Add questions in the Question Creator first — a test is made from the question bank.": "আগে প্রশ্ন তৈরি পাতায় প্রশ্ন যোগ করুন — পরীক্ষা প্রশ্নভান্ডার থেকে তৈরি হয়।",
    "e.g. Internal Assessment 1": "যেমন: অভ্যন্তরীণ মূল্যায়ন ১",
    "Opens on": "শুরুর তারিখ",
    "Opening time": "শুরুর সময়",
    "Closes on": "শেষের তারিখ",
    "Closing time": "শেষের সময়",
    "There is no student roster yet, so a student could restart the timer by refreshing the page. Import a class list (👥 Students) to enforce the time limit.": "এখনও কোনো শিক্ষার্থী তালিকা নেই, তাই পাতা রিফ্রেশ করে শিক্ষার্থী টাইমার আবার শুরু করতে পারে। সময়সীমা কার্যকর করতে ক্লাসের তালিকা আমদানি করুন (👥 শিক্ষার্থী)।",
    "➕ Create test": "➕ পরীক্ষা তৈরি করুন",
    "📋 Manage tests": "📋 পরীক্ষা পরিচালনা",
    "Select test": "পরীক্ষা বেছে নিন",
    "🗑️ Delete test": "🗑️ পরীক্ষা মুছুন",
    "Deleting a test does not delete the answers students already submitted.": "পরীক্ষা মুছলেও শিক্ষার্থীদের আগে জমা দেওয়া উত্তর মুছে যায় না।",
    "Please give the test a title.": "পরীক্ষার একটি নাম দিন।",
    "No tests yet. Create one in the first tab — until then students see one general test with all questions.": "এখনও কোনো পরীক্ষা নেই। প্রথম ট্যাবে একটি তৈরি করুন — তার আগে শিক্ষার্থীরা সব প্রশ্ন নিয়ে একটি সাধারণ পরীক্ষা দেখবে।",
    "Select at least one question.": "অন্তত একটি প্রশ্ন বেছে নিন।",
    "The closing time must be after the opening time.": "শেষের সময় শুরুর সময়ের পরে হতে হবে।",
    "🔑 Write down or download these PINs NOW. They are stored only in scrambled form and cannot be shown again (you can always generate a new PIN for a student).": "🔑 এই পিনগুলো এখনই লিখে রাখুন বা ডাউনলোড করুন। এগুলো শুধু গোপন রূপে সংরক্ষিত থাকে, আর দেখানো যাবে না (যেকোনো সময় শিক্ষার্থীর জন্য নতুন পিন তৈরি করা যায়)।",
    "📥 Download PIN sheet (CSV)": "📥 পিন তালিকা ডাউনলোড করুন (CSV)",
    "✅ I have saved the PINs — clear them from the screen": "✅ আমি পিনগুলো সংরক্ষণ করেছি — পর্দা থেকে সরিয়ে দিন",
    "👥 Student Roster & Logins": "👥 শিক্ষার্থী তালিকা ও লগইন",
    "Department of {0} — class list with roll numbers and private PINs": "{0} বিভাগ — রোল নম্বর ও ব্যক্তিগত পিনসহ ক্লাসের তালিকা",
    "Student login is ON: {0} student(s) on the roster. Only they can take tests here.": "শিক্ষার্থী লগইন চালু: তালিকায় {0} জন শিক্ষার্থী আছে। শুধু তারাই এখানে পরীক্ষা দিতে পারবে।",
    "No roster yet — students type their own name and roll number. Import a class list to switch on roll-number + PIN login (this also enforces one attempt per student and test time limits).": "এখনও কোনো তালিকা নেই — শিক্ষার্থীরা নিজেরাই নাম ও রোল নম্বর লেখে। রোল নম্বর + পিন দিয়ে লগইন চালু করতে ক্লাসের তালিকা আমদানি করুন (এতে প্রতি পরীক্ষায় একজন একবারই অংশ নিতে পারবে এবং সময়সীমাও কার্যকর হবে)।",
    "📥 Import class list": "📥 ক্লাসের তালিকা আমদানি করুন",
    "👥 Students": "👥 শিক্ষার্থী",
    "Columns: roll, name, and optionally semester. A header row is recommended.": "কলাম: roll, name এবং ঐচ্ছিকভাবে semester। প্রথম সারিতে শিরোনাম রাখা ভালো।",
    "📄 Download CSV template": "📄 CSV টেমপ্লেট ডাউনলোড করুন",
    "Upload class list (CSV)": "ক্লাসের তালিকা আপলোড করুন (CSV)",
    "…or paste it here (one student per line: roll, name, semester)": "…অথবা এখানে পেস্ট করুন (প্রতি লাইনে একজন: roll, name, semester)",
    "Also generate new PINs for students who are already on the roster": "তালিকায় আগে থেকে থাকা শিক্ষার্থীদের জন্যও নতুন পিন তৈরি করুন",
    "📥 Import students": "📥 শিক্ষার্থী আমদানি করুন",
    "The roster is empty.": "তালিকা ফাঁকা।",
    "#### ➕ Add one student": "#### ➕ একজন শিক্ষার্থী যোগ করুন",
    "Add student": "শিক্ষার্থী যোগ করুন",
    "Removing the whole roster switches this department back to anonymous mode (students type their own name and roll).": "পুরো তালিকা সরালে এই বিভাগ আবার বেনামি মোডে ফিরে যাবে (শিক্ষার্থীরা নিজেরাই নাম ও রোল লিখবে)।",
    "🗑️ Remove the whole roster": "🗑️ পুরো তালিকা সরান",
    "No students found. Check the columns and try again.": "কোনো শিক্ষার্থী পাওয়া যায়নি। কলামগুলো দেখে আবার চেষ্টা করুন।",
    "Imported: {0} new, {1} updated.": "আমদানি হয়েছে: {0} জন নতুন, {1} জন হালনাগাদ।",
    "Select student": "শিক্ষার্থী বেছে নিন",
    "🔑 Generate new PIN": "🔑 নতুন পিন তৈরি করুন",
    "🗑️ Remove student": "🗑️ শিক্ষার্থী সরান",
    "Enter a roll number and a name (a student with this roll may already exist).": "রোল নম্বর ও নাম লিখুন (এই রোলের শিক্ষার্থী হয়তো আগেই আছে)।",
    "Creating logins…": "লগইন তৈরি হচ্ছে…",
    "Search roll or name": "রোল বা নাম খুঁজুন",
    "##### 🛟 Automatic backups & restore": "##### 🛟 স্বয়ংক্রিয় ব্যাকআপ ও পুনরুদ্ধার",
    "A backup is made automatically when someone uses the app and the newest one is older than {0} hours. The latest {1} are kept. Backups contain all records (not uploaded files).": "কেউ অ্যাপ ব্যবহার করলে এবং সর্বশেষ ব্যাকআপ {0} ঘণ্টার চেয়ে পুরনো হলে নিজে থেকেই ব্যাকআপ নেওয়া হয়। সর্বশেষ {1}টি রাখা হয়। ব্যাকআপে সব তথ্য থাকে (আপলোড করা ফাইল নয়)।",
    "💾 Back up now": "💾 এখনই ব্যাকআপ নিন",
    "Latest backup: **{0}** ({1})": "সর্বশেষ ব্যাকআপ: **{0}** ({1})",
    "Backup created.": "ব্যাকআপ তৈরি হয়েছে।",
    "Select a backup": "একটি ব্যাকআপ বেছে নিন",
    "📥 Download this backup (JSON)": "📥 এই ব্যাকআপ ডাউনলোড করুন (JSON)",
    "Restoring REPLACES all current records (accounts, questions, tests, submissions…) with the backup. A safety copy of the current data is made first.": "পুনরুদ্ধার করলে বর্তমান সব তথ্য (অ্যাকাউন্ট, প্রশ্ন, পরীক্ষা, জমা…) ব্যাকআপের তথ্য দিয়ে বদলে যাবে। তার আগে বর্তমান তথ্যের একটি নিরাপত্তা-কপি রাখা হয়।",
    "Type RESTORE to confirm": "নিশ্চিত করতে RESTORE লিখুন",
    "♻️ Restore this backup": "♻️ এই ব্যাকআপ পুনরুদ্ধার করুন",
    "Restored {0} records.": "{0}টি তথ্য পুনরুদ্ধার হয়েছে।",
    "Type RESTORE (capital letters) to confirm.": "নিশ্চিত করতে বড় হাতের অক্ষরে RESTORE লিখুন।",
    "Test": "পরীক্ষা",
    "⚠️ Late submission — it arrived after the deadline.": "⚠️ দেরিতে জমা — শেষ সময়ের পরে এসেছে।",
    "⏰ Auto-submitted when the time limit ended.": "⏰ সময়সীমা শেষ হওয়ায় স্বয়ংক্রিয়ভাবে জমা হয়েছে।",
    "All tests": "সব পরীক্ষা",
    "📉 Test Comparison": "📉 পরীক্ষার তুলনা",
    "Comparison appears once two or more tests have finalised results.": "দুই বা তার বেশি পরীক্ষার চূড়ান্ত ফল হলে তুলনা দেখা যাবে।",
    "**Average score per test (%)**": "**পরীক্ষা অনুযায়ী গড় নম্বর (%)**",
    "🚪 Student logout": "🚪 শিক্ষার্থী লগআউট",
    "Enter both roll number and PIN.": "রোল নম্বর ও পিন দুটিই লিখুন।",
    "Invalid roll number or PIN.": "রোল নম্বর বা পিন ভুল।",
    "¼ of the question's marks": "প্রশ্নের নম্বরের ¼ অংশ",
    "⅓ of the question's marks": "প্রশ্নের নম্বরের ⅓ অংশ",
    "½ of the question's marks": "প্রশ্নের নম্বরের ½ অংশ",
    "Draft": "খসড়া",
    "Scheduled": "নির্ধারিত",
    "Open": "চালু",
    "Closed": "বন্ধ",
    "Test saved.": "পরীক্ষা সংরক্ষিত হয়েছে।",
    "Test updated.": "পরীক্ষা হালনাগাদ হয়েছে।",
    "Test deleted.": "পরীক্ষা মুছে ফেলা হয়েছে।",
    "General Assessment": "সাধারণ মূল্যায়ন",
    "Status": "অবস্থা",
    "Opens": "শুরু",
    "Closes": "শেষ",
    "Minutes": "মিনিট",
    "Students": "শিক্ষার্থীর সংখ্যা",
    "Name": "নাম",
    "Added": "যোগের তারিখ",
    "Submitted": "জমার সময়",
    "📚 Study Materials": "📚 অধ্যয়ন সামগ্রী",
    "📤 Upload Materials": "📤 সামগ্রী আপলোড",
    "📚 Study Materials & Syllabus": "📚 পাঠ্যসূচি ও অধ্যয়ন সামগ্রী",
    "Department of {0} — pick a folder, choose a material and download": "{0} বিভাগ — ফোল্ডার বেছে নিন, সামগ্রী নির্বাচন করুন ও ডাউনলোড করুন",
    "No study materials have been uploaded for this department yet. Please check back later.": "এই বিভাগের জন্য এখনও কোনো অধ্যয়ন সামগ্রী আপলোড করা হয়নি। পরে আবার দেখুন।",
    "Folder": "ফোল্ডার",
    "All folders": "সব ফোল্ডার",
    "All semesters": "সব সেমিস্টার",
    "Semester": "সেমিস্টার",
    "General": "সাধারণ",
    "Semester {0}": "সেমিস্টার {0}",
    "Search title or subject": "শিরোনাম বা বিষয় খুঁজুন",
    "{0} material(s) found": "{0}টি সামগ্রী পাওয়া গেছে",
    "Nothing matches your filters.": "আপনার বাছাইয়ের সঙ্গে কিছু মিলছে না।",
    "Title": "শিরোনাম",
    "Subject / Paper": "বিষয় / পেপার",
    "Size": "আকার",
    "Uploaded": "আপলোডের তারিখ",
    "ID": "আইডি",
    "Choose a material to download": "ডাউনলোডের জন্য সামগ্রী বেছে নিন",
    "📁 {0} › {1}": "📁 {0} › {1}",
    "**Subject / Paper:** {0}": "**বিষয় / পেপার:** {0}",
    "Uploaded by {0} on {1} · {2}": "{0} আপলোড করেছেন {1} তারিখে · {2}",
    "⬇️ Download {0}": "⬇️ {0} ডাউনলোড করুন",
    "Syllabus": "পাঠ্যসূচি (সিলেবাস)",
    "Lecture Notes": "লেকচার নোট",
    "Previous Year Questions": "আগের বছরের প্রশ্নপত্র",
    "Assignments / Question Banks": "অ্যাসাইনমেন্ট / প্রশ্নভান্ডার",
    "Reference Books & Other": "রেফারেন্স বই ও অন্যান্য",
    "📤 Upload Study Materials": "📤 অধ্যয়ন সামগ্রী আপলোড",
    "Department of {0} — add syllabus, notes and other materials to this department's folders": "{0} বিভাগ — এই বিভাগের ফোল্ডারে সিলেবাস, নোট ও অন্যান্য সামগ্রী যোগ করুন",
    "Uploaded {0} file(s) to the “{1}” folder.": "“{1}” ফোল্ডারে {0}টি ফাইল আপলোড হয়েছে।",
    "📤 Upload": "📤 আপলোড",
    "🗂️ Manage uploaded files": "🗂️ আপলোড করা ফাইল পরিচালনা",
    "Files are saved only in the {0} department's own folders — other departments never see them.": "ফাইলগুলো শুধু {0} বিভাগের নিজস্ব ফোল্ডারে সংরক্ষিত হয় — অন্য বিভাগ এগুলো কখনো দেখতে পায় না।",
    "Folder (category)": "ফোল্ডার (ধরন)",
    "Title (optional if you upload several files)": "শিরোনাম (একাধিক ফাইল দিলে ঐচ্ছিক)",
    "Subject / Paper (optional)": "বিষয় / পেপার (ঐচ্ছিক)",
    "e.g. Mechanics · PHYS-101": "যেমন: বলবিদ্যা · PHYS-101",
    "Description (optional)": "বিবরণ (ঐচ্ছিক)",
    "Choose file(s) to upload": "আপলোডের জন্য ফাইল বেছে নিন",
    "⬆️ Upload": "⬆️ আপলোড করুন",
    "Allowed: PDF, Word, PowerPoint, Excel, text, images, ZIP · max {0} MB per file": "অনুমোদিত: PDF, Word, PowerPoint, Excel, টেক্সট, ছবি, ZIP · প্রতি ফাইল সর্বোচ্চ {0} MB",
    "Please choose at least one file.": "অন্তত একটি ফাইল বেছে নিন।",
    "'{0}': file type not allowed.": "'{0}': এই ধরনের ফাইল অনুমোদিত নয়।",
    "'{0}' is larger than {1} MB and was skipped.": "'{0}' ফাইলটি {1} MB-এর চেয়ে বড়, তাই বাদ দেওয়া হয়েছে।",
    "No materials uploaded yet.": "এখনও কোনো সামগ্রী আপলোড করা হয়নি।",
    "Files in this department": "এই বিভাগের ফাইল",
    "Select material": "সামগ্রী বেছে নিন",
    "To move a file to another folder, delete it and upload it again.": "অন্য ফোল্ডারে সরাতে ফাইলটি মুছে আবার আপলোড করুন।",
    "💾 Save changes": "💾 পরিবর্তন সংরক্ষিত করুন",
    "Title cannot be empty.": "শিরোনাম ফাঁকা রাখা যাবে না।",
    "Updated.": "হালনাগাদ হয়েছে।",
    "Deleted.": "মুছে ফেলা হয়েছে।",
    "Page": "পাতা",
    "of {0} page(s)": "মোট {0}টি পাতা",
    "Slide": "স্লাইড",
    "🔗 Open the full PDF in a new tab": "🔗 পুরো PDF নতুন ট্যাবে খুলুন",
    "Preview not available for this PDF (it may be password-protected or damaged). Please download it.": "এই PDF-এর প্রিভিউ দেখানো যাচ্ছে না (এতে পাসওয়ার্ড থাকতে পারে বা ফাইলটি নষ্ট)। অনুগ্রহ করে ডাউনলোড করুন।",
    "Preview not available for this image.": "এই ছবির প্রিভিউ দেখানো যাচ্ছে না।",
    "Showing the text only (pictures and formatting are not shown).": "শুধু লেখা দেখানো হচ্ছে (ছবি ও ফরম্যাটিং দেখানো হয় না)।",
    "Direct preview is not available for this file type.": "এই ধরনের ফাইলের সরাসরি প্রিভিউ পাওয়া যায় না।",
    # ---- Chapter search & AI study guide ----
    "🔎 Find a Chapter or Topic Inside Books & Materials": "🔎 বই ও অধ্যয়ন সামগ্রীর ভেতরে অধ্যায় বা বিষয় খুঁজুন",
    "Type a topic, keyword, or concept (e.g. Gauss law, recursion, photosynthesis)": "একটি বিষয় বা মূল শব্দ লিখুন (যেমন: Gauss law, recursion, সালোকসংশ্লেষ)",
    "Search across all folders": "সব ফোল্ডারে খুঁজুন",
    "🔎 Search inside books": "🔎 বইয়ের ভেতরে খুঁজুন",
    "No indexed content matches that topic yet. Try simpler keywords or index unindexed books below.": "এই বিষয়ের সঙ্গে কোনো সূচিবদ্ধ অংশ মেলেনি। সহজ শব্দ দিয়ে খুঁজুন বা নিচে বইটি সূচিবদ্ধ করুন।",
    "📖 Open & Jump to Page {0}": "📖 খুলুন ও পাতা {0}-এ যান",
    "✨ Study Guide & Chapter Assistant": "✨ অধ্যায় সহায়ক ও স্টাডি গাইড",
    "📑 Chapters & Topic Search": "📑 অধ্যায় ও বিষয় অনুসন্ধান",
    "✨ Summarise, Illustrate & Examples": "✨ সারসংক্ষেপ, চিত্র ও উদাহরণ",
    "📇 Index this material for chapter search": "📇 অধ্যায় খোঁজার জন্য সামগ্রীটি সূচিবদ্ধ করুন",
    "Search inside this material": "এই সামগ্রীর ভেতরে খুঁজুন",
    "Choose chapter or section": "অধ্যায় বা অংশ বেছে নিন",
    "Custom page range": "নিজস্ব পাতার পরিসর",
    "Start page": "শুরুর পাতা",
    "End page": "শেষের পাতা",
    "✨ Generate Summary, Illustration & Guide": "✨ সারসংক্ষেপ, চিত্র ও উদাহরণ তৈরি করুন",
    "Generating summary, illustration and worked examples…": "সারসংক্ষেপ, চিত্র ও উদাহরণসহ নির্দেশিকা তৈরি হচ্ছে…",
    "📝 Section Summary": "📝 অধ্যায়ের সারসংক্ষেপ",
    "🎨 Conceptual Illustration": "🎨 ধারণাগত চিত্র (ডায়াগ্রাম)",
    "📘 Study Guide & Worked Examples": "📘 উদাহরণসহ স্টাডি গাইড",
    "📥 Download Study Guide (.md)": "📥 স্টাডি গাইড ডাউনলোড করুন (.md)",
    "Chapter / Topic Outline (optional — helps students search Drive books)": "অধ্যায় / বিষয়ের তালিকা (ঐচ্ছিক — Drive বই খুঁজতে সাহায্য করে)",
    "One per line, e.g. Ch 1 (pp. 1-24): Electrostatics, Gauss Law": "প্রতি লাইনে একটি, যেমন Ch 1 (pp. 1-24): Electrostatics, Gauss Law",
    "Try auto-indexing public Drive/web file (under {0} MB)": "পাবলিক Drive/ওয়েব ফাইল স্বয়ংক্রিয়ভাবে সূচিবদ্ধ করার চেষ্টা করুন ({0} MB-এর নিচে)",
    "Link to Digital Book / Study Material (optional)": "ডিজিটাল বই / অধ্যয়ন সামগ্রীর লিংক (ঐচ্ছিক)",
    "None": "কিছুই নয়",
    "🔎 Search Chapters & Summarise": "🔎 অধ্যায় খুঁজুন ও সারসংক্ষেপ দেখুন",
    "🔤 Bengali writing helper — type in English letters, get Bengali": "🔤 বাংলা লেখার সহায়ক — ইংরেজি অক্ষরে টাইপ করুন, বাংলা পান",
    "Added. Check the field in the form below.": "যোগ হয়েছে। নিচের ফর্মের ঘরটি দেখুন।",
    "⌨️ Phonetic typing": "⌨️ ফোনেটিক টাইপিং",
    "🌐 Translate English → Bengali": "🌐 ইংরেজি → বাংলা অনুবাদ",
    "Type the Bengali words in English letters. Put English words or formulas in {curly braces} to keep them unchanged.": "বাংলা শব্দ ইংরেজি অক্ষরে টাইপ করুন। ইংরেজি শব্দ বা সূত্র অপরিবর্তিত রাখতে সেগুলো {curly braces}-এর মধ্যে লিখুন।",
    "Type here (English letters)": "এখানে টাইপ করুন (ইংরেজি অক্ষরে)",
    "Write numbers in Bengali digits (০১২৩…)": "সংখ্যা বাংলা অঙ্কে লিখুন (০১২৩…)",
    "Turn a full stop into । ": "দাঁড়ি (.) কে । করুন",
    "**Bengali result** (press the copy icon, or use the button below):": "**বাংলা ফলাফল** (কপি আইকন চাপুন, অথবা নিচের বোতাম ব্যবহার করুন):",
    "Put the Bengali text into": "বাংলা লেখাটি যে ঘরে বসবে",
    "➕ Add to this field": "➕ এই ঘরে যোগ করুন",
    "📋 Typing guide": "📋 টাইপিং নির্দেশিকা",
    "Machine translation by Google Translate. The English text is sent over the internet. Always read and correct the result before using it.": "Google Translate-এর যান্ত্রিক অনুবাদ। ইংরেজি লেখাটি ইন্টারনেটের মাধ্যমে পাঠানো হয়। ব্যবহারের আগে ফলাফল পড়ে সংশোধন করে নিন।",
    "English text": "ইংরেজি লেখা",
    "🌐 Translate": "🌐 অনুবাদ করুন",
    "Please type some English text first.": "আগে কিছু ইংরেজি লেখা টাইপ করুন।",
    "The translation service could not be reached. Please use phonetic typing instead.": "অনুবাদ সেবার সঙ্গে যোগাযোগ করা যায়নি। অনুগ্রহ করে ফোনেটিক টাইপিং ব্যবহার করুন।",
    "Fetching Bengali suggestions…": "বাংলা শব্দের পরামর্শ আনা হচ্ছে…",
    "Google suggestions could not be reached - showing our own conversion and the typed word only.": "Google-এর পরামর্শ পাওয়া যায়নি - শুধু আমাদের নিজস্ব রূপান্তর ও টাইপ করা শব্দ দেখানো হচ্ছে।",
    "Only the first {0} words get a chooser; the rest use our own conversion.": "প্রথম {0}টি শব্দের জন্য তালিকা দেখানো হচ্ছে; বাকিগুলো আমাদের নিজস্ব রূপান্তর ব্যবহার করবে।",
    "**Choose the Bengali word for each typed word** (the first option is selected by default):": "**প্রতিটি টাইপ করা শব্দের জন্য সঠিক বাংলা শব্দ বেছে নিন** (প্রথম বিকল্পটি আগে থেকেই নির্বাচিত):",
    "🧹 Forget remembered choices": "🧹 মনে রাখা পছন্দ মুছুন",
    "Suggest Bengali words from Google (the typed words are sent to Google over the internet)": "Google থেকে বাংলা শব্দের পরামর্শ নিন (টাইপ করা শব্দ ইন্টারনেটের মাধ্যমে Google-এ পাঠানো হয়)",
    "🖨️ Printable report card — English + বাংলা (HTML)": "🖨️ ছাপার উপযোগী রিপোর্ট কার্ড — English + বাংলা (HTML)",
    "Use the HTML version if the name or remarks are in Bengali: open it, then Print → Save as PDF.": "নাম বা মন্তব্য বাংলায় থাকলে HTML সংস্করণটি ব্যবহার করুন: খুলে Print → Save as PDF করুন।",
    "**Faculty accounts in {0}:** {1}": "**{0} বিভাগের শিক্ষক অ্যাকাউন্ট:** {1}",
    "none yet": "এখনও নেই",
    "Preview not available for this file (it will still be submitted).": "এই ফাইলের প্রিভিউ দেখানো যাচ্ছে না (তবু এটি জমা হবে)।",
    "Preview not available — use the download button.": "প্রিভিউ দেখানো যাচ্ছে না — ডাউনলোড বোতাম ব্যবহার করুন।",
    "Q{0} · {1:g} marks · {2}": "প্রশ্ন {0} · {1:g} নম্বর · {2}",
    "MCQ": "বহুনির্বাচনী", "SHORT": "সংক্ষিপ্ত", "LONG": "দীর্ঘ", "CODE": "কোড",
    "Jhorehat, Andul-Mouri, Howrah, West Bengal - 711302": "ঝোড়হাট, আন্দুল-মৌড়ি, হাওড়া, পশ্চিমবঙ্গ - ৭১১৩০২",
    "⚙️ My Account": "⚙️ আমার অ্যাকাউন্ট",
    "Signed in as **{0}** · role: {1}": "লগইন করেছেন: **{0}** · ভূমিকা: {1}",
    "🚪 Sign Out": "🚪 লগ আউট",
    "You are using a temporary password. Set a new one to unlock the dashboards.": "আপনি একটি অস্থায়ী পাসওয়ার্ড ব্যবহার করছেন। ড্যাশবোর্ড খুলতে একটি নতুন পাসওয়ার্ড দিন।",
    "Current password": "বর্তমান পাসওয়ার্ড",
    "New password (min {0} chars, letters + digits)": "নতুন পাসওয়ার্ড (কমপক্ষে {0}টি অক্ষর, অক্ষর + সংখ্যা)",
    "Repeat new password": "নতুন পাসওয়ার্ড আবার লিখুন",
    "🔑 Change Password": "🔑 পাসওয়ার্ড পরিবর্তন করুন",
    "The new passwords do not match.": "নতুন পাসওয়ার্ড দুটি মিলছে না।",
    "🛡️ Administrator Console": "🛡️ অ্যাডমিনিস্ট্রেটর কনসোল",
    "Manage departmental faculty credentials": "বিভাগীয় শিক্ষকদের লগইন তথ্য পরিচালনা করুন",
    "👥 Faculty Accounts": "👥 শিক্ষক অ্যাকাউন্ট",
    "🧾 Audit Log": "🧾 অডিট লগ",
    "🗄️ Storage & Backup": "🗄️ সংরক্ষণ ও ব্যাকআপ",
    "Department": "বিভাগ",
    "#### ➕ Create faculty account": "#### ➕ শিক্ষক অ্যাকাউন্ট তৈরি করুন",
    "Most recent security events first (logins, failures, lockouts, password changes, finalised evaluations).": "সাম্প্রতিক নিরাপত্তা ঘটনা আগে দেখানো হচ্ছে (লগইন, ব্যর্থ চেষ্টা, লকআউট, পাসওয়ার্ড পরিবর্তন, চূড়ান্ত মূল্যায়ন)।",
    "🔌 Test / initialise storage connection": "🔌 সংরক্ষণ সংযোগ পরীক্ষা / প্রস্তুত করুন",
    "##### 💾 Backup": "##### 💾 ব্যাকআপ",
    "Exports all records (accounts, questions, submissions, marks, audit log) as one JSON file. Uploaded files and report PDFs are not included — keep that file somewhere safe and export regularly.": "সব তথ্য (অ্যাকাউন্ট, প্রশ্ন, জমা, নম্বর, অডিট লগ) একটি JSON ফাইলে সংরক্ষণ করা হয়। আপলোড করা ফাইল ও রিপোর্ট কার্ড PDF এতে থাকে না — ফাইলটি নিরাপদ জায়গায় রাখুন এবং নিয়মিত ব্যাকআপ নিন।",
    "Prepare backup file": "ব্যাকআপ ফাইল তৈরি করুন",
    "Username": "ইউজারনেম",
    "Temporary password": "অস্থায়ী পাসওয়ার্ড",
    "Create account": "অ্যাকাউন্ট তৈরি করুন",
    "#### 🔄 Reset password / remove": "#### 🔄 পাসওয়ার্ড রিসেট / অ্যাকাউন্ট মুছুন",
    "Account": "অ্যাকাউন্ট",
    "Storage backend: **{0}** — data survives restarts.": "সংরক্ষণ ব্যবস্থা: **{0}** — অ্যাপ রিস্টার্ট হলেও তথ্য থেকে যাবে।",
    "Storage backend: **local disk**. On Streamlit Cloud this is erased whenever the app restarts. Add SUPABASE_URL and SUPABASE_SERVICE_KEY to Secrets to make data permanent.": "সংরক্ষণ ব্যবস্থা: **লোকাল ডিস্ক**। Streamlit Cloud-এ অ্যাপ রিস্টার্ট হলে এটি মুছে যায়। তথ্য স্থায়ী করতে Secrets-এ SUPABASE_URL ও SUPABASE_SERVICE_KEY যোগ করুন।",
    "One-time Supabase setup SQL (SQL Editor → New query → Run)": "এককালীন Supabase সেটআপ SQL (SQL Editor → New query → Run)",
    "📥 Download backup (JSON)": "📥 ব্যাকআপ ডাউনলোড করুন (JSON)",
    "The teacher must change it at first login.": "শিক্ষককে প্রথমবার লগইনের সময় এটি বদলাতে হবে।",
    "New temporary password": "নতুন অস্থায়ী পাসওয়ার্ড",
    "Reset password": "পাসওয়ার্ড রিসেট করুন",
    "🗑️ Delete account": "🗑️ অ্যাকাউন্ট মুছুন",
    "Created `{0}`.": "`{0}` তৈরি হয়েছে।",
    "Password reset; teacher must change it at next login.": "পাসওয়ার্ড রিসেট হয়েছে; শিক্ষককে পরের লগইনে এটি বদলাতে হবে।",
    "Submissions": "জমা",
    "Evaluated": "মূল্যায়িত",
    "Average": "গড়",
    "Highest": "সর্বোচ্চ",
    "Pass rate": "পাসের হার",
    "##### 🧭 Evaluation progress": "##### 🧭 মূল্যায়নের অগ্রগতি",
    "**Departmental progress summary**": "**বিভাগীয় অগ্রগতির সারসংক্ষেপ**",
    "📊 Performance Analytics": "📊 ফলাফল বিশ্লেষণ",
    "Scores, distributions and progress — restricted to faculty": "নম্বর, বণ্টন ও অগ্রগতি — শুধুমাত্র শিক্ষকদের জন্য",
    "No submissions in this department yet.": "এই বিভাগে এখনও কোনো জমা পড়েনি।",
    "{0} of {1} submissions finalised": "{1}টির মধ্যে {0}টি জমা চূড়ান্ত হয়েছে",
    "Analytics appear once at least one evaluation is finalised.": "অন্তত একটি মূল্যায়ন চূড়ান্ত হলে বিশ্লেষণ দেখা যাবে।",
    "📈 Score Distribution": "📈 নম্বর বণ্টন",
    "🧩 Question Analysis": "🧩 প্রশ্ন বিশ্লেষণ",
    "🏅 Student Records": "🏅 শিক্ষার্থীদের ফলাফল",
    "**Score distribution (% bands)**": "**নম্বর বণ্টন (শতাংশের ভাগ)**",
    "Median {0:.1f}% · Std. deviation {1:.1f} · Lowest {2:.1f}%": "মধ্যমা {0:.1f}% · পরিমিত ব্যবধান {1:.1f} · সর্বনিম্ন {2:.1f}%",
    "**Average score per question (%)** — low bars flag difficult or poorly-taught topics": "**প্রশ্নভিত্তিক গড় নম্বর (%)** — কম মান কঠিন বা ঠিকমতো না বোঝানো বিষয় নির্দেশ করে",
    "**Average by question type (%)**": "**প্রশ্নের ধরন অনুযায়ী গড় (%)**",
    "**🏆 Top performers**": "**🏆 সেরা ফলাফল**",
    "**🚨 Needs attention (below pass mark)**": "**🚨 বিশেষ মনোযোগ প্রয়োজন (পাস নম্বরের নিচে)**",
    "**All finalised results**": "**সব চূড়ান্ত ফলাফল**",
    "📥 Download results (CSV)": "📥 ফলাফল ডাউনলোড করুন (CSV)",
    "**Average score by department (%)**": "**বিভাগ অনুযায়ী গড় নম্বর (%)**",
    "**Evaluation progress by department (%)**": "**বিভাগ অনুযায়ী মূল্যায়নের অগ্রগতি (%)**",
    "**Grade distribution**": "**গ্রেড বণ্টন**",
    "**Submissions per day**": "**দৈনিক জমার সংখ্যা**",
    "Everyone has passed 🎉": "সবাই পাস করেছে 🎉",
    "🌐 All Departments": "🌐 সব বিভাগ",
    "#### ➕ Add New Question": "#### ➕ নতুন প্রশ্ন যোগ করুন",
    "Question Type": "প্রশ্নার ধরন",
    "Question No.": "প্রশ্ন নং",
    "Identifier / Topic tag (optional)": "শনাক্তকারী / বিষয়ের ট্যাগ (ঐচ্ছিক)",
    "Max Marks": "পূর্ণমান",
    "Question Prompt": "প্রশ্ন",
    "💾 Save Question to Bank": "💾 প্রশ্নভান্ডারে সংরক্ষণ করুন",
    "#### 📚 Question Bank": "#### 📚 প্রশ্নভান্ডার",
    "Questions": "প্রশ্নসংখ্যা",
    "Total Marks": "মোট নম্বর",
    "MCQs": "বহুনির্বাচনী প্রশ্ন",
    "#### ✏️ Modify or Remove a Question": "#### ✏️ প্রশ্ন সম্পাদনা বা মুছে ফেলুন",
    "Edits never change submissions already made — each submission keeps its own copy of the paper.": "সম্পাদনা করলেও আগের জমা বদলায় না — প্রতিটি জমা নিজের প্রশ্নপত্রের কপি রাখে।",
    "Select question": "প্রশ্ন বেছে নিন",
    "#### 📄 Smart PDF / Scanned Image Importer": "#### 📄 স্মার্ট PDF / স্ক্যান করা ছবি থেকে প্রশ্ন আমদানি",
    "Upload Question Paper": "প্রশ্নপত্র আপলোড করুন",
    "Marks per imported question": "আমদানি করা প্রতিটি প্রশ্নের নম্বর",
    "Import as type": "যে ধরনের প্রশ্ন হিসেবে আমদানি হবে",
    "✍️ Question Creator Studio": "✍️ প্রশ্ন তৈরির স্টুডিও",
    "{0} — numbering, weightage, editing and import": "{0} — প্রশ্নের ক্রম, নম্বর নির্ধারণ, সম্পাদনা ও আমদানি",
    "Printed on the paper and report card, e.g. 1, 2a, Q3": "প্রশ্নপত্র ও রিপোর্ট কার্ডে ছাপা হবে, যেমন 1, 2a, Q3",
    "e.g. Unit 2 – Kinematics · CO3": "যেমন: ইউনিট ২ – গতিবিদ্যা · CO3",
    "Enter question text…": "প্রশ্ন লিখুন…",
    "No questions yet — add the first one above.": "এখনও কোনো প্রশ্ন নেই — উপরে প্রথম প্রশ্নটি যোগ করুন।",
    "Identifier / Topic": "শনাক্তকারী / বিষয়",
    "Prompt": "প্রশ্ন",
    "Correct option / model answer / rubric": "সঠিক উত্তর / আদর্শ উত্তর / মূল্যায়ন নির্দেশিকা",
    "🔄 Update": "🔄 হালনাগাদ করুন",
    "Confirm deletion": "মুছে ফেলা নিশ্চিত করুন",
    "🗑️ Delete": "🗑️ মুছুন",
    "Extracting and structuring text…": "লেখা বের করে সাজানো হচ্ছে…",
    "Option A": "বিকল্প A",
    "Option B": "বিকল্প B",
    "Option C": "বিকল্প C",
    "Option D": "বিকল্প D",
    "Correct Option": "সঠিক বিকল্প",
    "💡 Type at least 2 options above to activate the correct-option selector.": "💡 সঠিক বিকল্প বাছাই চালু করতে উপরে কমপক্ষে ২টি বিকল্প লিখুন।",
    "Reference solution / marking rubric": "আদর্শ সমাধান / নম্বর প্রদানের নির্দেশিকা",
    "Model answer / evaluation guidelines": "আদর্শ উত্তর / মূল্যায়ন নির্দেশিকা",
    "Question prompt cannot be empty.": "প্রশ্ন ফাঁকা রাখা যাবে না।",
    "Options (one per line)": "বিকল্পসমূহ (প্রতি লাইনে একটি)",
    "Number and prompt are required.": "প্রশ্ন নং ও প্রশ্ন আবশ্যক।",
    "Tick **Confirm deletion** first.": "আগে **মুছে ফেলা নিশ্চিত করুন** টিক দিন।",
    "🚀 Process & Import Questions": "🚀 প্রক্রিয়া করে প্রশ্ন আমদানি করুন",
    "Importer needs extra packages: {0}. See requirements.txt.": "আমদানির জন্য অতিরিক্ত প্যাজ দরকার: {0}। requirements.txt দেখুন।",
    "Expected logic, test cases, rubric…": "প্রত্যাশিত যুক্তি, টেস্ট কেস, নির্দেশিকা…",
    "Please give the question a number / identifier.": "প্রশ্নটির একটি নম্বর / শনাক্তকারী দিন।",
    "That question number is already used.": "এই প্রশ্ন নম্বরটি আগেই ব্যবহার করা হয়েছে।",
    "OCR could not extract readable text.": "OCR পড়ার মতো লেখা বের করতে পারেনি।",
    "Import error: {0}": "আমদানিতে ত্রুটি: {0}",
    "Question number **{0}** is already used in this department.": "প্রশ্ন নম্বর **{0}** এই বিভাগে আগেই ব্যবহৃত হয়েছে।",
    "MCQ needs ≥2 options and the answer must exactly match one of them.": "বহুনির্বাচনী প্রশ্নে কমপক্ষে ২টি বিকল্প লাগবে এবং সঠিক উত্তর একটি বিকল্পের সঙ্গে হুবহু মিলতে হবে।",
    "MCQs require at least 2 options.": "বহুনির্বাচনী প্রশ্নে কমপক্ষে ২টি বিকল্প লাগবে।",
    "Model key / rubric: {0}": "আদর্শ উত্তর / নির্দেশিকা: {0}",
    "👨‍🏫 Evaluation & Marking Dashboard": "👨‍🏫 মূল্যায়ন ও নম্বর প্রদান ড্যাশবোর্ড",
    "{0} — review code and scripts, award marks, issue report cards": "{0} — কোড ও উত্তরপত্র দেখুন, নম্বর দিন, রিপোর্ট কার্ড প্রদান করুন",
    "Pending": "অপেক্ষমাণ",
    "In review": "মূল্যায়নাধীন",
    "Finalised": "চূড়ান্ত",
    "Show": "দেখান",
    "### {0} · Roll {1} · `{2}`": "### {0} · রোল {1} · `{2}`",
    "Submitted {0}": "জমা দেওয়ার সময়: {0}",
    "Marks": "নম্বর",
    "Percentage": "শতকরা",
    "Grade": "গ্রেড",
    "Result": "ফলাফল",
    "📥 Download {0}": "📥 {0} ডাউনলোড করুন",
    "**Typed answer**\n\n{0}": "**টাইপ করা উত্তর**\n\n{0}",
    "**Submitted code (never executed):**": "**জমা দেওয়া কোড (কখনো চালানো হয় না):**",
    "No answer provided.": "কোনো উত্তর দেওয়া হয়নি।",
    "No student submissions yet.": "এখনও কোনো শিক্ষার্থী উত্তর জমা দেয়নি।",
    "Nothing in this category.": "এই ধরনে কিছু নেই।",
    "Select submission": "জমা বেছে নিন",
    "**Overall feedback:** {0}": "**সামগ্রিক মন্তব্য:** {0}",
    "Finalised by {0} on {1}": "{0} কর্তৃক {1} তারিখে চূড়ান্ত করা হয়েছে",
    "🔓 Re-open for editing": "🔓 সম্পাদনার জন্য আবার খুলুন",
    "Overall feedback for the student": "শিক্ষার্থীর জন্য সামগ্রিক মন্তব্য",
    "💾 Save Progress": "💾 অগ্রগতি সংরক্ষণ করুন",
    "✅ Finalise & Generate Report Card": "✅ চূড়ান্ত করুন ও রিপোর্ট কার্ড তৈরি করুন",
    "⚠️ Danger zone": "⚠️ বিপজ্জনক অংশ",
    "I understand this permanently deletes the submission and its files": "আমি বুঝেছি এতে জমা ও তার ফাইলগুলো স্থায়ীভাবে মুছে যাবে",
    "🗑️ Delete submission": "🗑️ জমা মুছুন",
    "📄 Download Report Card (PDF)": "📄 রিপোর্ট কার্ড ডাউনলোড করুন (PDF)",
    "File is missing in storage.": "ফাইলটি সংরক্ষণস্থলে পাওয়া যাচ্ছে না।",
    "Student choice: **{0}** — Correct ✅": "শিক্ষার্থীর পছন্দ: **{0}** — সঠিক ✅",
    "Student choice: **{0}** — Incorrect ❌ · Key: **{1}**": "শিক্ষার্থীর পছন্দ: **{0}** — ভুল ❌ · সঠিক উত্তর: **{1}**",
    "Install reportlab to generate PDFs: pip install reportlab": "PDF তৈরির জন্য reportlab ইনস্টল করুন: pip install reportlab",
    "Auto-awarded: {0:g} / {1:g}": "স্বয়ংক্রিয় নম্বর: {0:g} / {1:g}",
    "**Awarded:** {0:g} / {1:g}  \n**Remark:** {2}": "**প্রাপ্ত নম্বর:** {0:g} / {1:g}  \n**মন্তব্য:** {2}",
    "Marks (max {0:g})": "নম্বর (সর্বোচ্চ {0:g})",
    "Faculty remark": "শিক্ষকের মন্তব্য",
    "e.g. Correct logic, missing edge-case handling": "যেমন: যুক্তি সঠিক, প্রান্তিক ক্ষেত্র বিবেচনা করা হয়নি",
    "🎓 Departmental Repository, Assessment & Grading Portal": "🎓 বিভাগীয় ভান্ডার, মূল্যায়ন ও গ্রেডিং পোর্টাল",
    "<div class='dept-card'><h3 style='margin:0'>🏛️ Select Your Department</h3><div style='margin-top:6px'>Pick the department whose assessments and resources you need.</div></div>": "<div class='dept-card'><h3 style='margin:0'>🏛️ আপনার বিভাগ নির্বাচন করুন</h3><div style='margin-top:6px'>যে বিভাগের মূল্যায়ন ও তথ্য প্রয়োজন সেটি বেছে নিন।</div></div>",
    "Choose the academic department whose resources you want to access": "যে শিক্ষা বিভাগের তথ্য দেখতে চান সেটি বেছে নিন",
    "🚀 Enter Student Portal": "🚀 শিক্ষার্থী পোর্টালে প্রবেশ করুন",
    "##### 🎓 Students\nTake assessments, review and edit answers, then download your report card.": "##### 🎓 শিক্ষার্থী\nমূল্যায়নে অংশ নিন, উত্তর দেখে সংশোধন করুন, তারপর রিপোর্ট কার্ড ডাউনলোড করুন।",
    "##### 👨‍🏫 Faculty\nSign in from the sidebar to create questions, evaluate and view analytics.": "##### 👨‍🏫 শিক্ষক\nপাশের মেনু থেকে লগইন করে প্রশ্ন তৈরি করুন, মূল্যায়ন করুন ও বিশ্লেষণ দেখুন।",
    "##### 🛡️ Administrators\nManage departmental faculty credentials and monitor all departments.": "##### 🛡️ অ্যাডমিনিস্ট্রেটর\nবিভাগীয় শিক্ষকদের লগইন তথ্য পরিচালনা করুন এবং সব বিভাগ পর্যবেক্ষণ করুন।",
    "Select a department…": "একটি বিভাগ বেছে নিন…",
    "🔐 Faculty and administrators: open **Faculty Login** from the sidebar. Teacher pages are never shown to students.": "🔐 শিক্ষক ও অ্যাডমিনিস্ট্রেটর: পাশের মেনু থেকে **শিক্ষক লগইন** খুলুন। শিক্ষকদের পাতা শিক্ষার্থীদের কখনো দেখানো হয় না।",
    "🔐 Faculty Sign-In": "🔐 শিক্ষক লগইন",
    "Department-scoped credentials issued by the administrator": "অ্যাডমিনিস্ট্রেটর প্রদত্ত বিভাগভিত্তিক লগইন তথ্য",
    "After 5 failed attempts the account is locked for 5 minutes. Sessions expire after 30 idle minutes.": "৫ বার ভুল করলে অ্যাকাউন্ট ৫ মিনিট বন্ধ থাকবে। ৩০ মিনিট নিষ্ক্রিয় থাকলে সেশন শেষ হয়ে যাবে।",
    "Signing in to: **{0}**": "লগইন করছেন: **{0}** বিভাগে",
    "Select your department on the **Home** page first (administrators may sign in directly).": "আগে **হোম** পাতায় আপনার বিভাগ বেছে নিন (অ্যাডমিনিস্ট্রেটর সরাসরি লগইন করতে পারেন)।",
    "Password": "পাসওয়ার্ড",
    "🔓 Sign In": "🔓 লগইন",
    "#### Q{0}. {1}": "#### প্রশ্ন {0}। {1}",
    "{0:g} mark(s) · {1}{2}": "{0:g} নম্বর · {1}{2}",
    "📝 Take Assessment": "📝 মূল্যায়নে অংশ নিন",
    "Department of {0} — answer, review, modify, then submit": "{0} বিভাগ — উত্তর দিন, দেখে নিন, প্রয়োজনে বদলান, তারপর জমা দিন",
    "Student Name": "শিক্ষার্থীর নাম",
    "Roll Number": "রোল নম্বর",
    "💡 Nothing is final yet. After answering you will get a **review screen** where you can still edit answers and replace uploaded files before the final submission.": "💡 এখনও কিছু চূড়ান্ত হয়নি। উত্তর দেওয়ার পর একটি **পর্যালোচনা পাতা** পাবেন, যেখানে চূড়ান্ত জমার আগে উত্তর বদলানো ও আপলোড করা ফাইল পাল্টানো যাবে।",
    "👀 Review My Answers →": "👀 আমার উত্তর দেখুন →",
    "🔍 Review Before Final Submission": "🔍 চূড়ান্ত জমার আগে পর্যালোচনা",
    "Check everything. You can still go back and change any answer.": "সবকিছু ভালো করে দেখুন। আপনি এখনও ফিরে গিয়ে যেকোনো উত্তর বদলাতে পারেন।",
    "**Name:** {0}  ·  **Roll No.:** {1}  ·  **Department:** {2}": "**নাম:** {0}  ·  **রোল নং:** {1}  ·  **বিভাগ:** {2}",
    "✅ I confirm these answers are my own work and I want to submit them.": "✅ আমি নিশ্চিত করছি এই উত্তরগুলো আমার নিজের এবং আমি এগুলো জমা দিতে চাই।",
    "✏️ Edit My Answers": "✏️ আমার উত্তর সংশোধন করব",
    "🚀 Final Submit": "🚀 চূড়ান্ত জমা দিন",
    "🎉 Assessment submitted successfully, {0}!": "🎉 {0}, আপনার মূল্যায়ন সফলভাবে জমা হয়েছে!",
    "### Submission ID: `{0}`": "### জমার আইডি: `{0}`",
    "<div class='pin-card'>YOUR PRIVATE ACCESS PIN<div class='pin'>{0}</div><div>Shown only once — you need <b>Submission ID + PIN</b> to download your report card.</div></div>": "<div class='pin-card'>আপনার ব্যক্তিগত অ্যাক্সেস পিন<div class='pin'>{0}</div><div>এটি শুধু একবারই দেখানো হয় — রিপোর্ট কার্ড ডাউনলোড করতে <b>জমার আইডি + পিন</b> লাগবে।</div></div>",
    "📥 Download Submission Receipt": "📥 জমার রসিদ ডাউনলোড করুন",
    "🔄 Start a New Assessment": "🔄 নতুন মূল্যায়ন শুরু করুন",
    "🎓 My Report Card": "🎓 আমার রিপোর্ট কার্ড",
    "Enter the Submission ID and PIN you received after submitting": "জমা দেওয়ার পর পাওয়া জমার আইডি ও পিন লিখুন",
    "📎 Attached: **{0}** ({1:.1f} KB) — upload below to replace": "📎 সংযুক্ত: **{0}** ({1:.1f} KB) — বদলাতে নিচে নতুন ফাইল আপলোড করুন",
    "Remove": "সরান",
    "e.g. Rahul Sharma": "যেমন: রাহুল শর্মা",
    "e.g. 102": "যেমন: 102",
    "<br>": "<br>",
    "📎 **{0}:** `{1}` ({2:.1f} KB)": "📎 **{0}:** `{1}` ({2:.1f} KB)",
    "A submission already exists for this roll number. Please contact your faculty if this is a mistake.": "এই রোল নম্বরে আগেই একটি জমা আছে। ভুল হয়ে থাকলে শিক্ষকের সঙ্গে যোগাযোগ করুন।",
    "MCQ marks (auto-graded)": "বহুনির্বাচনী নম্বর (স্বয়ংক্রিয়)",
    "Other answers": "অন্যান্য উত্তর",
    "Department of {0}": "{0} বিভাগ",
    "No questions have been published for this department yet. Please check back later.": "এই বিভাগের জন্য এখনও কোনো প্রশ্ন প্রকাশিত হয়নি। পরে আবার দেখুন।",
    "Access PIN": "অ্যাক্সেস পিন",
    "🔎 Find My Report Card": "🔎 আমার রিপোর্ট কার্ড খুঁজুন",
    "Choose": "বেছে নিন",
    "Please enter both your name and roll number.": "আপনার নাম ও রোল নম্বর দুটিই লিখুন।",
    "⚠️ Not answered": "⚠️ উত্তর দেওয়া হয়নি",
    "Too many wrong PINs. Try again in {0} minute(s).": "অনেকবার ভুল পিন দেওয়া হয়েছে। {0} মিনিট পরে আবার চেষ্টা করুন।",
    "⏳ Your answers are received, but the faculty has not finalised the evaluation yet.": "⏳ আপনার উত্তর পাওয়া গেছে, কিন্তু শিক্ষক এখনও মূল্যায়ন চূড়ান্ত করেননি।",
    "Report card ready for **{0}** (Roll {1})": "**{0}** (রোল {1}) এর রিপোর্ট কার্ড প্রস্তুত",
    "Answer": "উত্তর",
    "Selected: **{0}**": "নির্বাচিত: **{0}**",
    "Submission ID or PIN is incorrect.": "জমার আইডি বা পিন সঠিক নয়।",
    "📄 Download Official Report Card (PDF)": "📄 অফিসিয়াল রিপোর্ট কার্ড ডাউনলোড করুন (PDF)",
    "Type a concise answer…": "সংক্ষিপ্ত উত্তর লিখুন…",
    "Code": "কোড",
    "PDF support (reportlab) is not installed on the server.": "সার্ভারে PDF সুবিধা (reportlab) ইনস্টল করা নেই।",
    "Write the detailed answer / derivation…": "বিস্তারিত উত্তর / প্রমাণ লিখুন…",
    "# Paste or type your Python code here (it is stored, never executed)": "# আপনার Python কোড এখানে পেস্ট বা টাইপ করুন (এটি শুধু সংরক্ষিত হয়, কখনো চালানো হয় না)",
    "Submission ID": "জমার আইডি",
    "e.g. {0}-0001": "যেমন: {0}-0001",
    "## 🎓 Portal": "## 🎓 পোর্টাল",
    "**Department:** {0}": "**বিভাগ:** {0}",
    "Navigate": "পাতা বেছে নিন",
    "⛔ Access denied. This page is restricted to faculty of the selected department.": "⛔ প্রবেশ নিষেধ। এই পাতা শুধু নির্বাচিত বিভাগের শিক্ষকদের জন্য।",
    "⛔ Access denied. Administrators only.": "⛔ প্রবেশ নিষেধ। শুধুমাত্র অ্যাডমিনিস্ট্রেটরদের জন্য।",
    "<span class='role-chip student'>STUDENT / GUEST</span>": "<span class='role-chip student'>শিক্ষার্থী / অতিথি</span>",
    "<span class='role-chip'>{0} · {1}</span>": "<span class='role-chip'>{0} · {1}</span>",
    "Session auto-expires after 30 idle minutes.": "৩০ মিনিট নিষ্ক্রিয় থাকলে সেশন নিজে থেকে শেষ হবে।",
    "💾 Storage problem: {0}": "💾 সংরক্ষণে সমস্যা: {0}",
    "Check the Supabase keys in Secrets and the setup SQL (Admin Console → Storage & Backup → Test connection).": "Secrets-এ Supabase কী এবং সেটআপ SQL ঠিক আছে কিনা দেখুন (অ্যাডমিন কনসোল → সংরক্ষণ ও ব্যাকআপ → সংযোগ পরীক্ষা)।",
    "Please select a department on the Home page first.": "আগে হোম পাতায় একটি বিভাগ বেছে নিন।",
    "🏠 Home": "🏠 হোম",
    "🔐 Faculty Login": "🔐 শিক্ষক লগইন",
    "✍️ Question Creator": "✍️ প্রশ্ন তৈরি",
    "👨‍🏫 Evaluation": "👨‍🏫 মূল্যায়ন",
    "📊 Analytics": "📊 বিশ্লেষণ",
    "🛡️ Admin Console": "🛡️ অ্যাডমিন কনসোল",
    "⚙️ Account": "⚙️ অ্যাকাউন্ট",
    "admin": "অ্যাডমিন",
    "teacher": "শিক্ষক",
    "ADMIN": "অ্যাডমিন",
    "TEACHER": "শিক্ষক",
    "All": "সব",
    "PENDING ⏳": "অপেক্ষমাণ ⏳",
    "IN REVIEW ✏️": "মূল্যায়নাধীন ✏️",
    "FINALISED ✅": "চূড়ান্ত ✅",
    "Multiple Choice (MCQ)": "বহুনির্বাচনী (MCQ)",
    "Short Answer": "সংক্ষিপ্ত উত্তর",
    "Long Answer / Descriptive": "দীর্ঘ উত্তর / বর্ণনামূলক",
    "Programming / Code": "প্রোগ্রামিং / কোড",
    "PASS ✅": "পাস ✅",
    "FAIL ❌": "ফেল ❌",
    "PASS": "পাস",
    "FAIL": "ফেল",
    "Awaiting faculty evaluation ⏳": "শিক্ষকের মূল্যায়নের অপেক্ষায় ⏳",
    "Code file": "কোড ফাইল",
    "Document / image": "নথি / ছবি",
    "📄 Upload handwritten answer (PDF / PNG / JPG) — optional": "📄 হাতে লেখা উত্তর আপলোড করুন (PDF / PNG / JPG) — ঐচ্ছিক",
    "📄 Upload handwritten answer script (PDF / PNG / JPG) — optional": "📄 হাতে লেখা উত্তরপত্র আপলোড করুন (PDF / PNG / JPG) — ঐচ্ছিক",
    "🐍 Upload code file (.py / .txt editor output)": "🐍 কোড ফাইল আপলোড করুন (.py / .txt)",
    "🖼️ Upload output screenshot / report (PDF / PNG / JPG) — optional": "🖼️ আউটপুটের স্ক্রিনশট / প্রতিবেদন আপলোড করুন (PDF / PNG / JPG) — ঐচ্ছিক",
    "— not selected —": "— নির্বাচিত হয়নি —",
    "MOVE YOUR MOUSE · EXPLORE THE BRIDGE": "মাউস নাড়ান · ঘুরে দেখুন",
    "Prabhu Jagatbandhu College": "প্রভু জগদ্বন্ধু কলেজ",
    "Language / ভাষা": "ভাষা / Language",
    "Use the menu on the left (☰ on phones) to switch language.": "ভাষা বদলাতে বাঁ পাশের মেনু (ফোনে ☰) ব্যবহার করুন।",
    "No.": "নং",
    "Identifier": "শনাক্তকারী",
    "Type": "ধরন",
    "Roll": "রোল",
    "Student": "শিক্ষার্থী",
    "Percent": "শতকরা (%)",
    "Max": "পূর্ণমান",
    "Date": "তারিখ",
    "Submission": "জমা",
    "Progress %": "অগ্রগতি %",
    "Avg %": "গড় %",
    "Pass rate %": "পাসের হার %",
    "Marks Awarded": "প্রাপ্ত নম্বর",
    "Enter both username and password.": "ইউজারনেম ও পাসওয়ার্ড দুটিই লিখুন।",
    "Select your department on the Home page first.": "আগে হোম পাতায় আপনার বিভাগ বেছে নিন।",
    "Invalid username or password.": "ইউজারনেম বা পাসওয়ার্ড ভুল।",
    "Password must contain both letters and digits.": "পাসওয়ার্ডে অক্ষর ও সংখ্যা দুটিই থাকতে হবে।",
    "Choose a different username.": "অন্য একটি ইউজারনেম বেছে নিন।",
    "That username already exists in this department.": "এই বিভাগে ইউজারনেমটি আগেই আছে।",
    "Account not found.": "অ্যাকাউন্ট পাওয়া যায়নি।",
    "Current password is incorrect.": "বর্তমান পাসওয়ার্ড ভুল।",
    "New password must differ from the current one.": "নতুন পাসওয়ার্ড বর্তমানটির থেকে আলাদা হতে হবে।",
    "⏱️ Your session expired. Please sign in again.": "⏱️ আপনার সেশন শেষ হয়ে গেছে। আবার লগইন করুন।",
    "🔑 Please set a new password to continue.": "🔑 চালিয়ে যেতে একটি নতুন পাসওয়ার্ড দিন।",
    "✅ Password updated. Use the NEW password the next time you sign in.": "✅ পাসওয়ার্ড বদলানো হয়েছে। পরেরবার লগইনে নতুন পাসওয়ার্ড ব্যবহার করুন।",
    "Finalised, but PDF support (reportlab) is not installed — run: pip install reportlab": "চূড়ান্ত হয়েছে, কিন্তু PDF সুবিধা (reportlab) ইনস্টল করা নেই — চালান: pip install reportlab",
    # ---- Departmental Library ----
    "📖 Department Library": "📖 বিভাগীয় গ্রন্থাগার",
    "Department Library": "বিভাগীয় গ্রন্থাগার",
    "Catalogue, issue & return, fines and library reports for this department": "এই বিভাগের ক্যাটালগ, ইস্যু ও রিটার্ন, জরিমানা এবং গ্রন্থাগার রিপোর্ট",
    "📚 Catalogue": "📚 ক্যাটালগ",
    "➕ Add / Accession": "➕ যোগ / অ্যাকসেশন",
    "🔄 Issue & Return": "🔄 ইস্যু ও রিটার্ন",
    "💰 Fines": "💰 জরিমানা",
    "📊 Library Reports": "📊 গ্রন্থাগার রিপোর্ট",
    "⚙️ Library Settings": "⚙️ গ্রন্থাগার সেটিংস",
    "My Loans": "আমার ধার",
    "Search catalogue": "ক্যাটালগ খুঁজুন",
    "Title / Author / Accession / ISBN": "শিরোনাম / লেখক / অ্যাকসেশন / ISBN",
    "All categories": "সব বিভাগ",
    "Available only": "শুধু উপলব্ধ",
    "No books in the catalogue yet.": "ক্যাটালগে এখনও কোনো বই নেই।",
    "Accession No.": "অ্যাকসেশন নং",
    "Title": "শিরোনাম",
    "Author": "লেখক",
    "Publisher": "প্রকাশক",
    "Year": "বছর",
    "ISBN": "আইএসবিএন",
    "Category": "বিভাগ",
    "Copies": "কপি",
    "Available": "উপলব্ধ",
    "Location": "অবস্থান",
    "Status": "স্থিতি",
    "available": "উপলব্ধ",
    "issued": "ইস্যু করা",
    "withdrawn": "প্রত্যাহার",
    "lost": "হারানো",
    "returned": "ফেরত",
    "overdue": "মেয়াদোত্তীর্ণ",
    "Add book to catalogue": "ক্যাটালগে বই যোগ করুন",
    "Accession number (leave blank to auto-generate)": "অ্যাকসেশন নম্বর (স্বয়ংক্রিয় তৈরির জন্য খালি রাখুন)",
    "Number of copies": "কপির সংখ্যা",
    "Shelf / Location": "শেল্ফ / অবস্থান",
    "Book added successfully.": "বই সফলভাবে যোগ হয়েছে।",
    "Accession number already exists.": "অ্যাকসেশন নম্বর ইতিমধ্যে আছে।",
    "Import books from CSV": "CSV থেকে বই আমদানি",
    "CSV columns: accession_no (optional), title, author, publisher, year, isbn, category, copies, location": "CSV কলাম: accession_no (ঐচ্ছিক), title, author, publisher, year, isbn, category, copies, location",
    "Books imported: {0} added, {1} skipped (duplicates or invalid).": "বই আমদানি: {0} যোগ, {1} বাদ (ডুপ্লিকেট বা অবৈধ)।",
    "Issue a book": "বই ইস্যু করুন",
    "Select book (available only)": "বই বেছে নিন (শুধু উপলব্ধ)",
    "Member type": "সদস্যের ধরন",
    "Student (from roster)": "শিক্ষার্থী (তালিকা থেকে)",
    "Faculty / Staff": "শিক্ষক / কর্মী",
    "Other member": "অন্য সদস্য",
    "Roll number": "রোল নম্বর",
    "Member name": "সদস্যের নাম",
    "Member ID / Username": "সদস্য আইডি / ইউজারনেম",
    "Due date": "ফেরতের তারিখ",
    "Issue book": "বই ইস্যু করুন",
    "Book issued successfully. Due: {0}": "বই সফলভাবে ইস্যু হয়েছে। ফেরতের তারিখ: {0}",
    "No available copies of this book.": "এই বইয়ের কোনো কপি উপলব্ধ নেই।",
    "Member already has the maximum number of books on loan.": "সদস্যের ইতিমধ্যে সর্বোচ্চ সংখ্যক বই ধারে আছে।",
    "Active loans": "সক্রিয় ধার",
    "No active loans.": "কোনো সক্রিয় ধার নেই।",
    "Return": "ফেরত নিন",
    "Renew": "নবায়ন",
    "Mark lost": "হারানো চিহ্নিত করুন",
    "Returned. Fine due: {0} {1}": "ফেরত নেওয়া হয়েছে। জরিমানা: {0} {1}",
    "Returned with no fine.": "জরিমানা ছাড়াই ফেরত নেওয়া হয়েছে।",
    "Renewed. New due date: {0}": "নবায়ন হয়েছে। নতুন ফেরতের তারিখ: {0}",
    "Renewal limit reached.": "নবায়নের সীমা শেষ।",
    "Book marked as lost. Full replacement fine may apply.": "বই হারানো হিসেবে চিহ্নিত। সম্পূর্ণ প্রতিস্থাপন জরিমানা প্রযোজ্য হতে পারে।",
    "Overdue loans": "মেয়াদোত্তীর্ণ ধার",
    "Days overdue": "মেয়াদোত্তীর্ণ দিন",
    "Fine amount": "জরিমানার পরিমাণ",
    "Record fine payment": "জরিমানা পরিশোধ নথিভুক্ত করুন",
    "Amount paid": "পরিশোধিত অর্থ",
    "Payment recorded.": "পরিশোধ নথিভুক্ত হয়েছে।",
    "Outstanding fines": "বকেয়া জরিমানা",
    "No outstanding fines.": "কোনো বকেয়া জরিমানা নেই।",
    "Loan period (days)": "ধারের মেয়াদ (দিন)",
    "Max books per member": "প্রতি সদস্যে সর্বোচ্চ বই",
    "Fine per day (₹)": "প্রতিদিন জরিমানা (₹)",
    "Renewal limit": "নবায়ন সীমা",
    "Accession number prefix": "অ্যাকসেশন নম্বর প্রিফিক্স",
    "Settings saved.": "সেটিংস সংরক্ষিত।",
    "Total books": "মোট বই",
    "Titles": "শিরোনাম",
    "Copies on loan": "ধারে থাকা কপি",
    "Overdue count": "মেয়াদোত্তীর্ণ সংখ্যা",
    "Fines collected": "আদায়কৃত জরিমানা",
    "Fines outstanding": "বকেয়া জরিমানা",
    "Most issued titles": "সবচেয়ে বেশি ইস্যু হওয়া শিরোনাম",
    "Recent issues": "সাম্প্রতিক ইস্যু",
    "Download circulation log (CSV)": "সার্কুলেশন লগ ডাউনলোড (CSV)",
    "Download catalogue (CSV)": "ক্যাটালগ ডাউনলোড (CSV)",
    "Edit book": "বই সম্পাদনা",
    "Withdraw book": "বই প্রত্যাহার",
    "Book updated.": "বই আপডেট হয়েছে।",
    "Book withdrawn from circulation.": "বই সার্কুলেশন থেকে প্রত্যাহার করা হয়েছে।",
    "You have no books on loan.": "আপনার কোনো বই ধারে নেই।",
    "Browse the departmental catalogue. Faculty manage issue, return and fines.": "বিভাগীয় ক্যাটালগ দেখুন। শিক্ষক ইস্যু, রিটার্ন ও জরিমানা পরিচালনা করেন।",
    "Only faculty of this department can manage the library (issue, return, fines, settings).": "শুধু এই বিভাগের শিক্ষকরাই গ্রন্থাগার পরিচালনা করতে পারেন (ইস্যু, রিটার্ন, জরিমানা, সেটিংস)।",
    "Issued to": "ইস্যু করা হয়েছে",
    "Issued on": "ইস্যুর তারিখ",
    "Due on": "ফেরতের তারিখ",
    "Returned on": "ফেরতের তারিখ",
    "Notes": "মন্তব্য",
    "Show withdrawn": "প্রত্যাহার করা দেখান",
    "Student loans (sign in with roll + PIN to see yours)": "শিক্ষার্থীর ধার (নিজের ধার দেখতে রোল + পিন দিয়ে লগইন করুন)",
    "📄 Scanned registers": "📄 স্ক্যান করা রেজিস্টার",
    "🔗 Google Drive / external link": "🔗 Google Drive / বাহ্যিক লিংক",
    "Add material by Google Drive link": "Google Drive লিংক দিয়ে সামগ্রী যোগ করুন",
    "Paste a shareable Google Drive (or any) link. The file stays on Drive — only the link is stored here (saves Supabase space).": "শেয়ারযোগ্য Google Drive (বা অন্য) লিংক পেস্ট করুন। ফাইল Drive-এই থাকে — এখানে শুধু লিংক সংরক্ষিত হয় (Supabase জায়গা বাঁচে)।",
    "Shareable link (Google Drive, OneDrive, etc.)": "শেয়ারযোগ্য লিংক (Google Drive, OneDrive ইত্যাদি)",
    "https://drive.google.com/file/d/...": "https://drive.google.com/file/d/...",
    "Add link": "লিংক যোগ করুন",
    "Link saved. Students will open it on Google Drive.": "লিংক সংরক্ষিত। শিক্ষার্থীরা Google Drive-এ খুলবে।",
    "Please paste a valid http(s) link.": "একটি বৈধ http(s) লিংক পেস্ট করুন।",
    "Open on Google Drive / external site": "Google Drive / বাহ্যিক সাইটে খুলুন",
    "This item is stored on Google Drive (or another external site). Nothing large is kept in the college portal database.": "এই আইটেম Google Drive (বা অন্য বাহ্যিক সাইটে) রাখা আছে। কলেজ পোর্টালের ডাটাবেসে বড় ফাইল নেই।",
    "Videos": "ভিডিও",
    "🎬 Video link (YouTube)": "🎬 ভিডিও লিংক (YouTube)",
    "Add video link (YouTube / external)": "ভিডিও লিংক যোগ করুন (YouTube / বাহ্যিক)",
    "Paste a YouTube or video link. Only the link is saved in the portal (uses no storage space).": "YouTube বা ভিডিও লিংক পেস্ট করুন। পোর্টালে শুধু লিংকটি সংরক্ষিত হয় (কোনো স্টোরেজ খরচ হয় না)।",
    "YouTube / video link": "YouTube / ভিডিও লিংক",
    "Add video link": "ভিডিও লিংক যোগ করুন",
    "Video link saved in the “Videos” folder.": "“ভিডিও” ফোল্ডারে ভিডিও লিংক সংরক্ষিত হয়েছে।",
    "🎬 Watch Video": "🎬 ভিডিও দেখুন",
    "This item is an external video link (such as YouTube).": "এই আইটেমটি একটি বাহ্যিক ভিডিও লিংক (যেমন YouTube)।",
    "External link": "বাহ্যিক লিংক",
    "File upload (uses Supabase space — keep small)": "ফাইল আপলোড (Supabase জায়গা ব্যবহার করে — ছোট রাখুন)",
    "Add scanned register by Google Drive link": "Google Drive লিংক দিয়ে স্ক্যান রেজিস্টার যোগ করুন",
    "Link materials use almost no Supabase storage. Prefer Drive links for books, large PYQs and scanned registers.": "লিংক-সামগ্রী প্রায় কোনো Supabase জায়গা নেয় না। বই, বড় PYQ ও স্ক্যান রেজিস্টারের জন্য Drive লিংক ব্যবহার করুন।",
    "Historical paper registers (accession, issue, fines) — upload photos or PDFs": "পুরনো কাগজের রেজিস্টার (অ্যাকসেশন, ইস্যু, জরিমানা) — ছবি বা PDF আপলোড করুন",
    "Upload scanned register or photo": "স্ক্যান করা রেজিস্টার বা ছবি আপলোড করুন",
    "Document type": "নথির ধরন",
    "Title / description": "শিরোনাম / বিবরণ",
    "e.g. Accession Register 2018–2022, pages 1–40": "যেমন অ্যাকসেশন রেজিস্টার ২০১৮–২০২২, পৃষ্ঠা ১–৪০",
    "Related accession no. (optional)": "সম্পর্কিত অ্যাকসেশন নং (ঐচ্ছিক)",
    "Upload document": "নথি আপলোড করুন",
    "Document uploaded.": "নথি আপলোড হয়েছে।",
    "No scanned registers uploaded yet.": "এখনও কোনো স্ক্যান করা রেজিস্টার আপলোড হয়নি।",
    "View / download": "দেখুন / ডাউনলোড",
    "Delete document": "নথি মুছুন",
    "Document deleted.": "নথি মুছে ফেলা হয়েছে।",
    "Scanned departmental registers and photos of old paper records. Faculty upload; everyone can view.": "বিভাগের স্ক্যান করা রেজিস্টার ও পুরনো কাগজের রেকর্ডের ছবি। শিক্ষক আপলোড করেন; সবাই দেখতে পারেন।",
    "Allowed: PDF, PNG, JPG · max {0} MB per file": "অনুমোদিত: PDF, PNG, JPG · প্রতি ফাইল সর্বোচ্চ {0} MB",
    "Uploaded by": "আপলোড করেছেন",
    "Open file": "ফাইল খুলুন",
    "Filter by type": "ধরন অনুযায়ী ফিল্টার",
    "All types": "সব ধরন",
    "How does the departmental library work?": "বিভাগীয় গ্রন্থাগার কীভাবে কাজ করে?",
    "Faculty add books (accession), issue them to students or staff, record returns and collect fines. Students can browse the catalogue and see their own loans after signing in with roll number and PIN.": "শিক্ষক বই যোগ করেন (অ্যাকসেশন), শিক্ষার্থী বা কর্মীকে ইস্যু করেন, ফেরত নেন এবং জরিমানা আদায় করেন। শিক্ষার্থীরা ক্যাটালগ দেখতে পারে এবং রোল নম্বর ও পিন দিয়ে লগইন করে নিজের ধার দেখতে পারে।",
    "Where are library records stored?": "গ্রন্থাগারের রেকর্ড কোথায় থাকে?",
    "In the same Supabase project as the rest of the portal, under each department. Backups include library data.": "পোর্টালের বাকি অংশের মতোই একই Supabase প্রকল্পে, প্রতিটি বিভাগের অধীনে। ব্যাকআপে গ্রন্থাগারের তথ্যও থাকে।",
    "Can students issue books themselves?": "শিক্ষার্থীরা কি নিজেরাই বই ইস্যু করতে পারে?",
    "No. Only department faculty can issue, renew, return or mark books lost. Students browse and view their loans.": "না। শুধু বিভাগের শিক্ষকরাই ইস্যু, নবায়ন, ফেরত বা হারানো চিহ্নিত করতে পারেন। শিক্ষার্থীরা ক্যাটালগ ও নিজের ধার দেখতে পারে।",
    "In **Study Materials** you can also preview a PDF on screen, save its pages as PNG pictures, and use **🔎 Find a Chapter or Topic Inside Books & Materials** to jump to the right chapter.": "**অধ্যয়ন সামগ্রী** পাতায় আপনি PDF পর্দায় প্রিভিউ দেখতে, তার পাতাগুলো PNG ছবি হিসেবে সংরক্ষণ করতে এবং সঠিক অধ্যায়ে পৌঁছাতে **🔎 বই ও অধ্যয়ন সামগ্রীর ভেতরে অধ্যায় বা বিষয় খুঁজুন** ব্যবহার করতে পারেন।",
    "Open **✨ Summarise, Illustrate & Examples** on a material to get a summary, a diagram and worked examples for a chapter or a page range.": "কোনো সামগ্রীতে **✨ সারসংক্ষেপ, চিত্র ও উদাহরণ** খুলে একটি অধ্যায় বা পাতার পরিসরের সারসংক্ষেপ, চিত্র ও সমাধান-সহ উদাহরণ পান।",
    "Open **Department Library** to search your department's catalogue by title, author, accession number or ISBN. Use the category filter or **Available only** to narrow the list. Books marked **Digital Copy** can be searched chapter by chapter.": "আপনার বিভাগের ক্যাটালগে নাম, লেখক, অ্যাকসেশন নম্বর বা ISBN দিয়ে খুঁজতে **বিভাগীয় গ্রন্থাগার** খুলুন। তালিকা ছোট করতে বিভাগ ফিল্টার বা **শুধু উপলব্ধ** ব্যবহার করুন। **Digital Copy** চিহ্নিত বই অধ্যায় ধরে খুঁজে দেখা যায়।",
    "Sign in with your roll number and PIN, then open **My Loans** in the library to see your borrowed books, due dates and fines. Books are issued and returned by faculty only.": "রোল নম্বর ও পিন দিয়ে লগইন করে গ্রন্থাগারের **আমার ধার** ট্যাবে আপনার নেওয়া বই, ফেরতের তারিখ ও জরিমানা দেখুন। বই ইস্যু ও ফেরত নেন শুধু শিক্ষকরা।",
    "The **Scanned registers** tab in the library shows scanned copies of the department's old paper registers.": "গ্রন্থাগারের **স্ক্যান করা রেজিস্টার** ট্যাবে বিভাগের পুরনো কাগজের রেজিস্টারের স্ক্যান কপি দেখা যায়।",
    "In **Question Creator**, open **🔤 Bengali writing helper** to type Bengali in English letters or translate English text into Bengali, then add the result to your question.": "**প্রশ্ন তৈরি**-তে **🔤 বাংলা লেখার সহায়ক** খুলে ইংরেজি অক্ষরে বাংলা টাইপ করুন বা ইংরেজি লেখা বাংলায় অনুবাদ করুন, তারপর ফলাফল আপনার প্রশ্নে যোগ করুন।",
    "In **Upload Materials**, use **🔗 Google Drive / external link** to add a book or large file by its shareable link — only the link is stored, which saves space. Add a chapter outline (one line per chapter) so students can search inside it.": "**সামগ্রী আপলোড**-এ **🔗 Google Drive / বাহ্যিক লিংক** ব্যবহার করে শেয়ার-করা লিংক দিয়ে বই বা বড় ফাইল যোগ করুন — শুধু লিংকটি সংরক্ষিত হয়, ফলে জায়গা বাঁচে। প্রতিটি অধ্যায়ের জন্য এক লাইন করে অধ্যায়ের তালিকা দিন, যাতে শিক্ষার্থীরা ভেতরে খুঁজতে পারে।",
    "**Department Library → ⚙️ Library Settings:** set the loan period, books allowed per member, fine per day, renewal limit and accession number prefix once.": "**বিভাগীয় গ্রন্থাগার → ⚙️ গ্রন্থাগার সেটিংস:** ধারের মেয়াদ, প্রতি সদস্যের সর্বোচ্চ বই, প্রতিদিনের জরিমানা, নবায়নের সীমা ও অ্যাকসেশন নম্বরের প্রিফিক্স একবার ঠিক করে নিন।",
    "**Department Library → ➕ Add / Accession:** add books one by one (leave the accession number blank to get the next one automatically) or import many from a CSV. You can link a book to its digital copy in Study Materials.": "**বিভাগীয় গ্রন্থাগার → ➕ যোগ / অ্যাকসেশন:** একটি একটি করে বই যোগ করুন (অ্যাকসেশন নম্বর ফাঁকা রাখলে পরের নম্বর নিজে থেকেই বসে) অথবা CSV থেকে একসঙ্গে অনেক বই আমদানি করুন। কোনো বইয়ের ডিজিটাল কপি অধ্যয়ন সামগ্রীতে থাকলে সেটির সঙ্গে লিংক করে দিতে পারেন।",
    "**Department Library → 🔄 Issue & Return:** issue a book to a student (from the class list), faculty/staff or another member, then renew, return or mark it lost under **Active loans**.": "**বিভাগীয় গ্রন্থাগার → 🔄 ইস্যু ও রিটার্ন:** কোনো শিক্ষার্থী (ক্লাসের তালিকা থেকে), শিক্ষক/কর্মী বা অন্য সদস্যকে বই ইস্যু করুন, তারপর **সক্রিয় ধার**-এর তালিকা থেকে নবায়ন, ফেরত বা হারানো চিহ্নিত করুন।",
    "**💰 Fines** lists overdue loans and lets you record payments. **📄 Scanned registers** keeps scans or Drive links of old registers, and **📊 Library Reports** shows totals, most issued titles and a downloadable circulation log.": "**💰 জরিমানা** ট্যাবে মেয়াদোত্তীর্ণ ধার দেখা ও জরিমানা পরিশোধ নথিভুক্ত করা যায়। **📄 স্ক্যান করা রেজিস্টার**-এ পুরনো রেজিস্টারের স্ক্যান বা Drive লিংক রাখা হয়, আর **📊 গ্রন্থাগার রিপোর্ট**-এ মোট সংখ্যা, সবচেয়ে বেশি ইস্যু হওয়া বই ও ডাউনলোডযোগ্য ইস্যু-লগ দেখা যায়।",
    "You can manage the library of any department: select it on **Home**, then open **Department Library**.": "যেকোনো বিভাগের গ্রন্থাগার আপনি পরিচালনা করতে পারেন: **হোম** পাতায় বিভাগ বেছে **বিভাগীয় গ্রন্থাগার** খুলুন।",
    "To switch on AI study guides, add `GEMINI_API_KEY` (a free key from Google AI Studio) to Streamlit Secrets. Without it, students see only a basic extract.": "AI-ভিত্তিক সারসংক্ষেপ চালু করতে Streamlit Secrets-এ `GEMINI_API_KEY` (Google AI Studio-র বিনামূল্যের কী) যোগ করুন। এটি না থাকলে শিক্ষার্থীরা শুধু একটি সাধারণ সারাংশ দেখতে পায়।",
    "How do I see the books I have borrowed and my fine?": "আমি কোন কোন বই ধার নিয়েছি এবং আমার জরিমানা কত, তা কীভাবে দেখব?",
    "Sign in with your roll number and PIN, then open **Department Library → My Loans**. Each book shows its issue date, due date and the fine so far (charged per day after the due date).": "রোল নম্বর ও পিন দিয়ে লগইন করে **বিভাগীয় গ্রন্থাগার → আমার ধার** খুলুন। প্রতিটি বইয়ের ইস্যুর তারিখ, ফেরতের তারিখ ও এখন পর্যন্ত জরিমানা দেখানো হয় (ফেরতের তারিখের পর থেকে প্রতিদিনের হিসাবে)।",
    "What does 'Digital Copy' mean in the library catalogue?": "গ্রন্থাগারের ক্যাটালগে 'Digital Copy' মানে কী?",
    "The book also exists in **Study Materials**. Press **🔎 Search Chapters & Summarise** below the catalogue to look for a topic inside it.": "বইটি **অধ্যয়ন সামগ্রী**-তেও আছে। এর ভেতরে কোনো বিষয় খুঁজতে ক্যাটালগের নিচের **🔎 অধ্যায় খুঁজুন ও সারসংক্ষেপ দেখুন** চাপুন।",
    "What are the scanned registers in the library?": "গ্রন্থাগারের স্ক্যান করা রেজিস্টার কী?",
    "Scans or photos of the department's old paper registers (accession, issue/return, fines, stock verification). Faculty upload them and everyone can view them; some are Google Drive links.": "বিভাগের পুরনো কাগজের রেজিস্টারের (অ্যাকসেশন, ইস্যু/রিটার্ন, জরিমানা, স্টক যাচাই) স্ক্যান বা ছবি। শিক্ষকরা আপলোড করেন, সবাই দেখতে পারে; কিছু রেজিস্টার Google Drive লিংক।",
    "How do I find a topic inside a book or my notes?": "কোনো বই বা নোটের ভেতরে একটি বিষয় কীভাবে খুঁজব?",
    "In **Study Materials**, open **🔎 Find a Chapter or Topic Inside Books & Materials**, type a keyword (for example Gauss law) and open a result. Only indexed materials are searched. If a file is not indexed yet, open it and press **📇 Index this material for chapter search**. Google Drive books can be searched only when a teacher has added a chapter outline or indexed them.": "**অধ্যয়ন সামগ্রী** পাতায় **🔎 বই ও অধ্যয়ন সামগ্রীর ভেতরে অধ্যায় বা বিষয় খুঁজুন** খুলে একটি কীওয়ার্ড (যেমন Gauss law) লিখুন এবং ফলাফল খুলুন। শুধু সূচিবদ্ধ সামগ্রীতেই খোঁজা হয়। কোনো ফাইল এখনও সূচিবদ্ধ না হলে সেটি খুলে **📇 অধ্যায় খোঁজার জন্য সামগ্রীটি সূচিবদ্ধ করুন** চাপুন। Google Drive-এর বই তখনই খোঁজা যায় যখন শিক্ষক অধ্যায়ের তালিকা যোগ করেছেন বা সেটি সূচিবদ্ধ করেছেন।",
    "How do I get a summary and worked examples of a chapter?": "কোনো অধ্যায়ের সারসংক্ষেপ ও উদাহরণ কীভাবে পাব?",
    "Open the material, go to **✨ Summarise, Illustrate & Examples**, choose a chapter or a page range and press **✨ Generate Summary, Illustration & Guide**. You can download the guide as a .md file. A guide that was made before opens instantly; for new ones please wait a few seconds between requests. If the AI key is not set up, only a basic extract is shown.": "সামগ্রীটি খুলে **✨ সারসংক্ষেপ, চিত্র ও উদাহরণ** ট্যাবে যান, একটি অধ্যায় বা পাতার পরিসর বেছে **✨ সারসংক্ষেপ, চিত্র ও উদাহরণ তৈরি করুন** চাপুন। গাইডটি .md ফাইল হিসেবে ডাউনলোড করা যায়। আগে তৈরি হওয়া গাইড সঙ্গে সঙ্গে খোলে; নতুন গাইডের জন্য দুটি অনুরোধের মাঝে কয়েক সেকেন্ড অপেক্ষা করুন। AI কী সেট করা না থাকলে শুধু একটি সাধারণ সারাংশ দেখানো হয়।",
    "Can I save a page of a PDF as a picture?": "PDF-এর কোনো পাতা কি ছবি হিসেবে সংরক্ষণ করা যায়?",
    "Yes. In the preview of a material, open **📸 Save page screenshot(s)**, choose the pages and download them as PNG (several pages come as a ZIP).": "হ্যাঁ। সামগ্রীর প্রিভিউয়ে **📸 Save page screenshot(s)** খুলে পাতা বেছে PNG হিসেবে ডাউনলোড করুন (একাধিক পাতা ZIP-এ আসে)।",
    "How do I add books to the library?": "গ্রন্থাগারে বই কীভাবে যোগ করব?",
    "Open **Department Library → ➕ Add / Accession**. Fill in the title and details; leave the accession number blank to get the next one automatically (based on the prefix in Library Settings). For many books, import a CSV with the columns accession_no (optional), title, author, publisher, year, isbn, category, copies, location.": "**বিভাগীয় গ্রন্থাগার → ➕ যোগ / অ্যাকসেশন** খুলুন। নাম ও অন্যান্য তথ্য দিন; অ্যাকসেশন নম্বর ফাঁকা রাখলে প্রিফিক্স অনুযায়ী (গ্রন্থাগার সেটিংসে দেওয়া) পরের নম্বর নিজে থেকেই বসে। অনেক বই একসঙ্গে যোগ করতে এই কলামগুলো-সহ একটি CSV আমদানি করুন: accession_no (ঐচ্ছিক), title, author, publisher, year, isbn, category, copies, location।",
    "How do I issue, renew or return a book?": "বই ইস্যু, নবায়ন বা ফেরত কীভাবে করব?",
    "In **🔄 Issue & Return**, choose the book, the member type (student from the class list, faculty/staff or other) and the loan period, then press **Issue book**. Under **Active loans** you can renew, return or mark a book as lost.": "**🔄 ইস্যু ও রিটার্ন** ট্যাবে বই, সদস্যের ধরন (ক্লাসের তালিকার শিক্ষার্থী, শিক্ষক/কর্মী বা অন্য) ও ধারের মেয়াদ বেছে **বই ইস্যু করুন** চাপুন। **সক্রিয় ধার**-এর তালিকা থেকে নবায়ন, ফেরত নেওয়া বা হারানো চিহ্নিত করা যায়।",
    "How are library fines calculated?": "গ্রন্থাগারের জরিমানা কীভাবে হিসাব হয়?",
    "Fine = days overdue × the fine per day in **⚙️ Library Settings** (the default is ₹2 a day). Counting starts after the due date. Record payments in **💰 Fines**. A book marked lost is charged at least 30 days' fine.": "জরিমানা = মেয়াদ পেরোনো দিনের সংখ্যা × **⚙️ গ্রন্থাগার সেটিংস**-এ দেওয়া প্রতিদিনের জরিমানা (ডিফল্ট দিনে ₹২)। ফেরতের তারিখের পর থেকে গোনা শুরু হয়। পরিশোধ **💰 জরিমানা** ট্যাবে নথিভুক্ত করুন। হারানো বইয়ের জন্য কমপক্ষে ৩০ দিনের জরিমানা ধরা হয়।",
    "How long can a book be kept, and how many can one person borrow?": "একটি বই কতদিন রাখা যায় এবং একজন কতগুলো বই নিতে পারেন?",
    "By default 14 days, up to 3 books per member and 1 renewal. Change these in **⚙️ Library Settings**.": "ডিফল্টে ১৪ দিন, প্রতি সদস্য সর্বোচ্চ ৩টি বই এবং ১ বার নবায়ন। এগুলো **⚙️ গ্রন্থাগার সেটিংস**-এ বদলানো যায়।",
    "How do I link a library book to its digital copy?": "গ্রন্থাগারের বইয়ের সঙ্গে তার ডিজিটাল কপি কীভাবে লিংক করব?",
    "Upload the book to **Study Materials** first. Then add or edit the book in **📚 Catalogue** and choose it under **Link to Digital Book / Study Material (optional)**. The catalogue then shows a Digital Copy and a chapter-search button.": "আগে বইটি **অধ্যয়ন সামগ্রী**-তে আপলোড করুন। তারপর **📚 ক্যাটালগ** ট্যাবে বইটি যোগ বা সম্পাদনা করার সময় **ডিজিটাল বই / অধ্যয়ন সামগ্রীর লিংক (ঐচ্ছিক)** থেকে সেটি বেছে নিন। এরপর ক্যাটালগে Digital Copy ও অধ্যায় খোঁজার বোতাম দেখা যাবে।",
    "Can I remove a book from circulation?": "কোনো বই কি ধার দেওয়া বন্ধ করা যায়?",
    "Yes. In **📚 Catalogue**, select the book under **Edit book** and press **Withdraw book**. A withdrawn book cannot be issued; tick **Show withdrawn** to see it again.": "হ্যাঁ। **📚 ক্যাটালগ** ট্যাবে **বই সম্পাদনা** অংশে বইটি বেছে **বই প্রত্যাহার** চাপুন। প্রত্যাহার করা বই ইস্যু করা যায় না; আবার দেখতে **প্রত্যাহার করা দেখান** টিক দিন।",
    "Where do I keep scanned old registers, and should I upload or link them?": "পুরনো স্ক্যান করা রেজিস্টার কোথায় রাখব, আপলোড করব না লিংক দেব?",
    "Use **📄 Scanned registers**: upload a PDF, PNG or JPG (up to 25 MB) or paste a Google Drive link. A link stores almost nothing in Supabase, so prefer it for large files.": "**📄 স্ক্যান করা রেজিস্টার** ট্যাব ব্যবহার করুন: PDF, PNG বা JPG (২৫ MB পর্যন্ত) আপলোড করুন অথবা Google Drive লিংক দিন। লিংক দিলে Supabase-এ প্রায় কিছুই জমা হয় না, তাই বড় ফাইলের জন্য লিংক দেওয়াই ভালো।",
    "How do I add a Google Drive book to Study Materials?": "অধ্যয়ন সামগ্রীতে Google Drive-এর বই কীভাবে যোগ করব?",
    "In **Upload Materials → 🔗 Google Drive / external link**, paste the shareable link and add a chapter outline, one per line, for example `Ch 1 (pp. 1-24): Electrostatics, Gauss Law`. Students can then search topics inside the book. Only the link is stored, so it uses almost no space.": "**সামগ্রী আপলোড → 🔗 Google Drive / বাহ্যিক লিংক**-এ শেয়ার-করা লিংক দিন এবং এক লাইনে একটি করে অধ্যায়ের তালিকা লিখুন, যেমন `Ch 1 (pp. 1-24): Electrostatics, Gauss Law`। তাহলে শিক্ষার্থীরা বইয়ের ভেতরে বিষয় খুঁজতে পারবে। শুধু লিংকটি সংরক্ষিত হয়, তাই জায়গা প্রায় লাগে না।",
    "How can I type Bengali questions without a Bengali keyboard?": "বাংলা কিবোর্ড ছাড়া বাংলা প্রশ্ন কীভাবে লিখব?",
    "In **Question Creator**, open **🔤 Bengali writing helper**. Use **⌨️ Phonetic typing** to write Bengali words in English letters (put English words or formulas in {curly braces}), or **🌐 Translate English → Bengali**. Translation and the optional Google word suggestions send your text to Google over the internet.": "**প্রশ্ন তৈরি** পাতায় **🔤 বাংলা লেখার সহায়ক** খুলুন। **⌨️ ফোনেটিক টাইপিং**-এ ইংরেজি অক্ষরে বাংলা শব্দ লিখুন (ইংরেজি শব্দ বা সূত্র {কোঁকড়া বন্ধনী}-র মধ্যে রাখুন), অথবা **🌐 ইংরেজি → বাংলা অনুবাদ** ব্যবহার করুন। অনুবাদ এবং ঐচ্ছিক Google শব্দ-পরামর্শে আপনার লেখা ইন্টারনেটের মাধ্যমে Google-এ পাঠানো হয়।",
    "Can I manage the library of every department?": "আমি কি সব বিভাগের গ্রন্থাগার পরিচালনা করতে পারি?",
    "Yes. Select the department on **Home** and open **Department Library**: administrators have the same rights there as the department's faculty.": "হ্যাঁ। **হোম** পাতায় বিভাগ বেছে **বিভাগীয় গ্রন্থাগার** খুলুন: সেখানে অ্যাডমিনিস্ট্রেটরের অধিকার সেই বিভাগের শিক্ষকের মতোই।",
    "How do I switch on AI summaries (study guides)?": "AI সারসংক্ষেপ (স্টাডি গাইড) কীভাবে চালু করব?",
    "Get a free key from Google AI Studio and add it as `GEMINI_API_KEY` in Streamlit Secrets (`GEMINI_MODEL` is optional). A guide is saved after it is first made, and there is a short wait between new ones to protect the free quota. Without a key, students see a basic extract.": "Google AI Studio থেকে একটি বিনামূল্যের কী নিয়ে Streamlit Secrets-এ `GEMINI_API_KEY` নামে যোগ করুন (`GEMINI_MODEL` ঐচ্ছিক)। একটি গাইড প্রথমবার তৈরি হলে সংরক্ষিত থাকে, আর বিনামূল্যের কোটা বাঁচাতে নতুন গাইডের মাঝে অল্প অপেক্ষা করতে হয়। কী না থাকলে শিক্ষার্থীরা একটি সাধারণ সারাংশ দেখে।",
    "Open **Feedback Survey** to rate your department's curriculum, teaching, evaluation and resources. It is anonymous: no name or roll number is stored.": "আপনার বিভাগের পাঠ্যক্রম, শিক্ষণ, মূল্যায়ন ও শিক্ষা-সম্পদ নিয়ে নম্বর দিতে **মতামত সমীক্ষা** খুলুন। এটি বেনামি: কোনো নাম বা রোল নম্বর সংরক্ষিত হয় না।",
    "In **Question Creator**, add **Course Outcome(s)** (for example CO1, CO2) to each question. **Analytics → CO Attainment** then shows how well each outcome was achieved.": "**প্রশ্ন তৈরি**-তে প্রতিটি প্রশ্নে **কোর্স আউটকাম** (যেমন CO1, CO2) যোগ করুন। তারপর **বিশ্লেষণ → CO অর্জন**-এ দেখা যাবে প্রতিটি আউটকাম কতটা অর্জিত হয়েছে।",
    "Open **Feedback Survey → Results & Action Taken** to see average ratings, read comments and record what the department did about the feedback.": "গড় রেটিং দেখতে, মন্তব্য পড়তে এবং মতামতের ভিত্তিতে বিভাগ কী করেছে তা লিখে রাখতে **মতামত সমীক্ষা → ফলাফল ও গৃহীত পদক্ষেপ** খুলুন।",
    "Open **NAAC Evidence** to download a ready summary (PDF and CSV tables) of assessments, CO attainment, study materials, library and feedback for an academic year.": "একটি শিক্ষাবর্ষের মূল্যায়ন, CO অর্জন, অধ্যয়ন সামগ্রী, গ্রন্থাগার ও মতামতের তৈরি সারসংক্ষেপ (PDF ও CSV সারণি) নামাতে **NAAC প্রমাণ** খুলুন।",
    "Is the feedback survey really anonymous?": "মতামত সমীক্ষা কি সত্যিই বেনামি?",
    "Yes. Only your ratings, the kind of respondent you chose, your optional programme or semester and your written comments are saved. No name, roll number or login is stored.": "হ্যাঁ। শুধু আপনার রেটিং, আপনার বেছে নেওয়া উত্তরদাতার ধরন, ঐচ্ছিক কোর্স/সেমেস্টার এবং লিখিত মন্তব্য সংরক্ষিত হয়। কোনো নাম, রোল নম্বর বা লগইন সংরক্ষিত হয় না।",
    "Can I fill the survey more than once?": "আমি কি সমীক্ষাটি একাধিকবার পূরণ করতে পারি?",
    "The portal cannot tell anonymous responses apart, so please submit it once per semester. Faculty can remove duplicate or test entries.": "বেনামি উত্তরগুলিকে আলাদা করে চেনা যায় না, তাই অনুগ্রহ করে প্রতি সেমেস্টারে একবারই জমা দিন। শিক্ষকরা পুনরাবৃত্ত বা পরীক্ষামূলক উত্তর সরিয়ে দিতে পারেন।",
    "How do I record Course Outcomes for a question?": "কোনো প্রশ্নের কোর্স আউটকাম কীভাবে নথিভুক্ত করব?",
    "In **Question Creator**, type the outcome in **Course Outcome(s)**, for example `CO1` or `CO1, CO3`. You can edit it later. Older questions that have a tag such as CO3 in their Identifier are picked up automatically.": "**প্রশ্ন তৈরি**-তে **কোর্স আউটকাম** ঘরে আউটকাম লিখুন, যেমন `CO1` বা `CO1, CO3`। পরে সম্পাদনাও করা যায়। যেসব পুরনো প্রশ্নের শনাক্তকারীতে CO3-এর মতো ট্যাগ আছে সেগুলি নিজে থেকেই ধরা হয়।",
    "How is CO attainment calculated?": "CO অর্জন কীভাবে হিসাব হয়?",
    "A student meets the target for a CO when they score at least the target % (default 50) of the marks on all questions tagged with that CO. The CO level depends on the share of students who meet it: Level 3 at 70% or more, Level 2 at 60%, Level 1 at 50%. You can change all of these under **Analytics → CO Attainment**. Only finalised submissions are counted.": "কোনো CO-এর ট্যাগ-করা সব প্রশ্নের নম্বরের অন্তত লক্ষ্য শতাংশ (ডিফল্ট ৫০) পেলে শিক্ষার্থী সেই CO-র লক্ষ্য পূরণ করেছে ধরা হয়। CO-র স্তর নির্ভর করে লক্ষ্য পূরণকারী শিক্ষার্থীদের অনুপাতের ওপর: ৭০% বা বেশি হলে স্তর ৩, ৬০% হলে স্তর ২, ৫০% হলে স্তর ১। এগুলি **বিশ্লেষণ → CO অর্জন**-এ বদলানো যায়। শুধু চূড়ান্ত করা জমাগুলি গোনা হয়।",
    "Where do I see the feedback results?": "মতামতের ফলাফল কোথায় দেখব?",
    "Open **Feedback Survey** and choose **Results & Action Taken**. You see averages by area and by statement, written comments and a CSV download, and you can record the action taken.": "**মতামত সমীক্ষা** খুলে **ফলাফল ও গৃহীত পদক্ষেপ** বেছে নিন। সেখানে বিষয় ও বক্তব্য অনুযায়ী গড়, লিখিত মন্তব্য ও CSV ডাউনলোড পাবেন, এবং গৃহীত পদক্ষেপ লিখে রাখতে পারবেন।",
    "What is on the NAAC Evidence page?": "NAAC প্রমাণ পাতায় কী আছে?",
    "A summary for one academic year (July to June): assessments and pass percentages, question bank and CO attainment, study materials, library holdings and circulation, and feedback with the action taken. Download it as a PDF or as CSV tables in a ZIP file. It contains no student names or roll numbers and does not calculate a NAAC score.": "একটি শিক্ষাবর্ষের (জুলাই থেকে জুন) সারসংক্ষেপ: মূল্যায়ন ও পাসের হার, প্রশ্নভান্ডার ও CO অর্জন, অধ্যয়ন সামগ্রী, গ্রন্থাগারের সংগ্রহ ও ইস্যু, এবং মতামত ও গৃহীত পদক্ষেপ। এটি PDF হিসেবে বা ZIP ফাইলে CSV সারণি হিসেবে নামানো যায়। এতে কোনো শিক্ষার্থীর নাম বা রোল নম্বর নেই এবং এটি NAAC স্কোর হিসাব করে না।",
    "Where is the feedback survey data stored?": "মতামত সমীক্ষার তথ্য কোথায় সংরক্ষিত হয়?",
    "In the same Supabase project as the rest of the portal, under each department. Backups include it.": "পোর্টালের বাকি তথ্যের মতোই একই Supabase প্রকল্পে, প্রতিটি বিভাগের অধীনে। ব্যাকআপে এটিও থাকে।",
    "📋 Feedback Survey": "📋 মতামত সমীক্ষা",
    "📑 NAAC Evidence": "📑 NAAC প্রমাণ",
    "{0} — structured, anonymous feedback on curriculum, teaching, evaluation and resources": "{0} — পাঠ্যক্রম, শিক্ষণ, মূল্যায়ন ও শিক্ষা-সম্পদ নিয়ে কাঠামোবদ্ধ, বেনামি মতামত",
    "📝 Give Feedback": "📝 মতামত দিন",
    "📊 Results & Action Taken": "📊 ফলাফল ও গৃহীত পদক্ষেপ",
    "Thank you! Your feedback has been recorded anonymously.": "ধন্যবাদ! আপনার মতামত বেনামিভাবে নথিভুক্ত হয়েছে।",
    "Submit another response": "আরেকটি উত্তর জমা দিন",
    "Your answers are anonymous: no name or roll number is stored. Rate each statement from 1 (strongly disagree) to 5 (strongly agree).": "আপনার উত্তর বেনামি: কোনো নাম বা রোল নম্বর সংরক্ষিত হয় না। প্রতিটি বক্তব্যকে ১ (সম্পূর্ণ অসম্মত) থেকে ৫ (সম্পূর্ণ সম্মত) স্কেলে নম্বর দিন।",
    "You are a": "আপনি একজন",
    "Programme / semester (optional)": "কোর্স / সেমেস্টার (ঐচ্ছিক)",
    "What do you like most about the department?": "বিভাগের কোন বিষয়টি আপনার সবচেয়ে ভালো লাগে?",
    "What should be improved?": "কী কী উন্নতি হওয়া উচিত?",
    "📨 Submit feedback": "📨 মতামত জমা দিন",
    "Please rate all {0} statements ({1} still unanswered).": "অনুগ্রহ করে সব {0}টি বক্তব্যে নম্বর দিন ({1}টি বাকি)।",
    "No feedback responses yet.": "এখনও কোনো মতামত জমা পড়েনি।",
    "Responses": "উত্তর সংখ্যা",
    "Overall satisfaction (average of 5)": "সামগ্রিক সন্তুষ্টি (৫-এর মধ্যে গড়)",
    "Overall satisfied (4–5)": "সামগ্রিকভাবে সন্তুষ্ট (৪–৫)",
    "**Responses by respondent type**": "**উত্তরদাতার ধরন অনুযায়ী উত্তর**",
    "**Average rating by area (1–5)**": "**বিষয় অনুযায়ী গড় রেটিং (১–৫)**",
    "📥 Download all responses (CSV)": "📥 সব উত্তর নামান (CSV)",
    "💬 Comments": "💬 মন্তব্য",
    "No written comments yet.": "এখনও কোনো লিখিত মন্তব্য নেই।",
    "🗑️ Remove a response (spam or test entries)": "🗑️ একটি উত্তর সরান (বাজে বা পরীক্ষামূলক এন্ট্রি)",
    "Select response": "উত্তর বেছে নিন",
    "##### ✅ Action taken on feedback": "##### ✅ মতামতের ভিত্তিতে গৃহীত পদক্ষেপ",
    "Record what the department did in response to the feedback. NAAC asks for the action-taken report.": "মতামতের প্রেক্ষিতে বিভাগ কী করেছে তা লিখে রাখুন। NAAC গৃহীত পদক্ষেপের প্রতিবেদন চায়।",
    "Add an action-taken note": "গৃহীত পদক্ষেপের একটি নোট যোগ করুন",
    "💾 Save note": "💾 নোট সংরক্ষণ করুন",
    "Course Outcome(s) (optional)": "কোর্স আউটকাম (ঐচ্ছিক)",
    "e.g. CO1, CO2": "যেমন CO1, CO2",
    "Used for CO-attainment reports and NAAC evidence. Separate several outcomes with commas.": "CO অর্জন প্রতিবেদন ও NAAC প্রমাণের জন্য ব্যবহৃত হয়। একাধিক আউটকাম কমা দিয়ে আলাদা করুন।",
    "🎯 CO Attainment": "🎯 CO অর্জন",
    "##### 🎯 Course Outcome (CO) attainment": "##### 🎯 কোর্স আউটকাম (CO) অর্জন",
    "Tag each question with its Course Outcome(s), for example CO1 or CO2, in the Question Creator. A student meets the target for a CO when they score at least the target % of the marks on the questions tagged with that CO; the CO level follows the share of students who meet the target.": "প্রশ্ন তৈরি পাতায় প্রতিটি প্রশ্নে তার কোর্স আউটকাম (যেমন CO1 বা CO2) ট্যাগ করুন। কোনো CO-তে ট্যাগ-করা প্রশ্নগুলির নম্বরের অন্তত লক্ষ্য শতাংশ পেলে শিক্ষার্থী সেই CO-র লক্ষ্য পূরণ করেছে ধরা হয়; CO-র স্তর লক্ষ্য পূরণকারী শিক্ষার্থীদের অনুপাত অনুযায়ী ঠিক হয়।",
    "Target score per student (%)": "প্রতি শিক্ষার্থীর লক্ষ্য নম্বর (%)",
    "Level 1 when students meeting target ≥ (%)": "লক্ষ্য পূরণকারী শিক্ষার্থী ≥ (%) হলে স্তর ১",
    "Level 2 when ≥ (%)": "≥ (%) হলে স্তর ২",
    "Level 3 when ≥ (%)": "≥ (%) হলে স্তর ৩",
    "Questions tagged with a CO": "CO ট্যাগ-করা প্রশ্ন",
    "No CO-tagged questions in the finalised submissions yet. Add Course Outcome(s) to your questions in the Question Creator.": "চূড়ান্ত জমাগুলিতে এখনও CO ট্যাগ-করা কোনো প্রশ্ন নেই। প্রশ্ন তৈরি পাতায় আপনার প্রশ্নে কোর্স আউটকাম যোগ করুন।",
    "Level 3 = highest attainment, Level 0 = target not reached by the minimum share of students.": "স্তর ৩ = সর্বোচ্চ অর্জন, স্তর ০ = ন্যূনতম অনুপাতের শিক্ষার্থীও লক্ষ্যে পৌঁছায়নি।",
    "📥 Download CO attainment (CSV)": "📥 CO অর্জন নামান (CSV)",
    "Ready summaries of assessment, outcome, library, material and feedback records — for IQAC, AQAR and the SSR": "মূল্যায়ন, ফলাফল, গ্রন্থাগার, সামগ্রী ও মতামত নথির তৈরি সারসংক্ষেপ — IQAC, AQAR ও SSR-এর জন্য",
    "This page only collects what the portal already holds. It supports your documentation but does not replace institution-wide data, and it does not calculate any NAAC score.": "এই পাতা শুধু পোর্টালে যা আছে তা একত্র করে। এটি আপনার নথিভুক্তিকে সহায়তা করে, প্রতিষ্ঠানব্যাপী তথ্যের বিকল্প নয়, এবং কোনো NAAC স্কোর হিসাব করে না।",
    "Academic year (July–June)": "শিক্ষাবর্ষ (জুলাই–জুন)",
    "All records": "সব নথি",
    "🧭 Where this evidence fits (draft NAAC attributes)": "🧭 এই প্রমাণ কোথায় কাজে লাগে (খসড়া NAAC অ্যাট্রিবিউট)",
    "Attribute names follow the draft Binary Accreditation framework; confirm them against the final NAAC manual.": "অ্যাট্রিবিউটের নাম খসড়া বাইনারি অ্যাক্রেডিটেশন কাঠামো অনুযায়ী; চূড়ান্ত NAAC ম্যানুয়ালের সঙ্গে মিলিয়ে নিন।",
    "📄 Download evidence summary (PDF)": "📄 প্রমাণ সারসংক্ষেপ নামান (PDF)",
    "🗂️ Download all tables (CSV in a ZIP)": "🗂️ সব সারণি নামান (ZIP-এ CSV)",
    "PDF could not be built: {0}": "PDF তৈরি করা যায়নি: {0}",
    "Strongly disagree": "সম্পূর্ণ অসম্মত",
    "Disagree": "অসম্মত",
    "Neutral": "নিরপেক্ষ",
    "Agree": "সম্মত",
    "Strongly agree": "সম্পূর্ণ সম্মত",
    "Alumnus / Alumna": "প্রাক্তনী",
    "Parent": "অভিভাবক",
    "Employer": "নিয়োগকর্তা",
    "Curriculum": "পাঠ্যক্রম",
    "Teaching & learning": "শিক্ষণ ও শিখন",
    "Evaluation": "মূল্যায়ন",
    "Learning resources": "শিক্ষা-সম্পদ",
    "Support & environment": "সহায়তা ও পরিবেশ",
    "Overall": "সামগ্রিক",
    "The syllabus is relevant to current needs and real-life applications of the subject.": "পাঠ্যক্রম বর্তমান প্রয়োজন ও বিষয়টির বাস্তব প্রয়োগের সঙ্গে প্রাসঙ্গিক।",
    "What I am expected to learn (course outcomes) is explained clearly at the start.": "আমাকে কী শিখতে হবে (কোর্সের প্রত্যাশিত ফলাফল) তা শুরুতেই স্পষ্টভাবে জানানো হয়।",
    "Teachers explain concepts clearly and complete the syllabus on time.": "শিক্ষকরা বিষয়বস্তু স্পষ্টভাবে বোঝান এবং যথাসময়ে পাঠ্যক্রম শেষ করেন।",
    "Teachers use ICT tools, practicals and real-life examples to teach.": "শিক্ষকরা পড়াতে আইসিটি সরঞ্জাম, ব্যবহারিক ও বাস্তব উদাহরণ ব্যবহার করেন।",
    "Teachers are approachable and give timely guidance and mentoring.": "শিক্ষকরা সহজে যোগাযোগযোগ্য এবং সময়মতো দিকনির্দেশনা ও পরামর্শ দেন।",
    "Tests and assessments are fair and match what was taught.": "পরীক্ষা ও মূল্যায়ন ন্যায্য এবং যা পড়ানো হয়েছে তার সঙ্গে সামঞ্জস্যপূর্ণ।",
    "Marks, remarks and feedback are given on time and are transparent.": "নম্বর, মন্তব্য ও প্রতিক্রিয়া সময়মতো ও স্বচ্ছভাবে দেওয়া হয়।",
    "Study materials provided by the department are adequate and easy to find.": "বিভাগ থেকে দেওয়া অধ্যয়ন সামগ্রী যথেষ্ট এবং সহজে খুঁজে পাওয়া যায়।",
    "Library books and resources are adequate and well managed.": "গ্রন্থাগারের বই ও সম্পদ যথেষ্ট এবং সুপরিচালিত।",
    "Laboratory, classroom and computing facilities support my learning.": "ল্যাবরেটরি, শ্রেণিকক্ষ ও কম্পিউটার সুবিধা আমার শেখায় সহায়ক।",
    "The department is supportive and inclusive, and complaints are handled fairly.": "বিভাগ সহায়ক ও অন্তর্ভুক্তিমূলক, এবং অভিযোগ ন্যায্যভাবে নিষ্পত্তি করা হয়।",
    "I am encouraged to take part in co-curricular and skill-building activities.": "সহ-পাঠক্রমিক ও দক্ষতা-নির্মাণমূলক কার্যক্রমে অংশ নিতে আমাকে উৎসাহ দেওয়া হয়।",
    "Overall, I am satisfied with the quality of education in this department.": "সামগ্রিকভাবে, এই বিভাগের শিক্ষার মানে আমি সন্তুষ্ট।",
    "In **Storage & Backup**, connect a second file storage (Backblaze B2 or Cloudflare R2, 10 GB free each) so big files do not fill Supabase, and use **Show storage usage** to watch the limits.": "**সংরক্ষণ ও ব্যাকআপ**-এ একটি দ্বিতীয় ফাইল সংরক্ষণ (Backblaze B2 বা Cloudflare R2, প্রতিটি ১০ GB বিনামূল্যে) সংযুক্ত করুন, যাতে বড় ফাইল Supabase ভরে না ফেলে, এবং সীমা নজরে রাখতে **Show storage usage** চাপুন।",
    "Why connect a second file storage?": "দ্বিতীয় ফাইল সংরক্ষণ কেন সংযুক্ত করব?",
    "Supabase's free plan allows 1 GB of files and a 500 MB database. A second file storage (Backblaze B2 or Cloudflare R2, 10 GB free each) is a larger place for big files such as study materials, books and answer scans. Records always stay in Supabase; only files are routed.": "Supabase-এর বিনামূল্যের পরিকল্পনায় ১ GB ফাইল ও ৫০০ MB ডাটাবেস মেলে। দ্বিতীয় ফাইল সংরক্ষণ (Backblaze B2 বা Cloudflare R2, প্রতিটি ১০ GB বিনামূল্যে) অধ্যয়ন সামগ্রী, বই ও উত্তরপত্রের স্ক্যানের মতো বড় ফাইলের জন্য বড় জায়গা। রেকর্ড সবসময় Supabase-এই থাকে; শুধু ফাইলগুলি ভাগ করে রাখা হয়।",
    "Backblaze B2 or Cloudflare R2: which should we use?": "Backblaze B2 না Cloudflare R2: কোনটি ব্যবহার করব?",
    "Both work with the portal. Backblaze B2 gives the first 10 GB free and its sign-up page says no credit card is required; downloads are free up to three times the data you store. Cloudflare R2 also gives 10 GB free with free downloads, but Cloudflare asks for a payment method when R2 is activated. If both are configured, Backblaze B2 is used.": "দুটিই পোর্টালের সঙ্গে কাজ করে। Backblaze B2 প্রথম ১০ GB বিনামূল্যে দেয় এবং তাদের সাইন-আপ পাতা বলছে ক্রেডিট কার্ড লাগে না; সংরক্ষিত তথ্যের তিনগুণ পর্যন্ত ডাউনলোড বিনামূল্যে। Cloudflare R2-ও ১০ GB বিনামূল্যে ও বিনামূল্যে ডাউনলোড দেয়, কিন্তু R2 চালু করার সময় Cloudflare একটি পেমেন্ট পদ্ধতি চায়। দুটিই কনফিগার করা থাকলে Backblaze B2 ব্যবহৃত হয়।",
    "How do I connect the second file storage?": "দ্বিতীয় ফাইল সংরক্ষণ কীভাবে সংযুক্ত করব?",
    "Create a private bucket and an application key limited to it. Add the secrets to Streamlit Secrets: `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET` and `B2_ENDPOINT` for Backblaze B2, or `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and `R2_BUCKET` for Cloudflare R2. Add `boto3` to requirements.txt, reboot the app and press **Test second storage** in **Admin Console → Storage & Backup**.": "একটি ব্যক্তিগত (private) বাকেট এবং শুধু সেটির জন্য একটি অ্যাপ্লিকেশন কী তৈরি করুন। Streamlit Secrets-এ Backblaze B2-এর জন্য `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET` ও `B2_ENDPOINT`, অথবা Cloudflare R2-এর জন্য `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` ও `R2_BUCKET` যোগ করুন। requirements.txt-এ `boto3` যোগ করুন, অ্যাপ রিবুট করুন এবং **অ্যাডমিন কনসোল → সংরক্ষণ ও ব্যাকআপ**-এ **Test second storage** চাপুন।",
    "What happens to files uploaded before the second storage was connected?": "দ্বিতীয় সংরক্ষণ সংযুক্ত করার আগে আপলোড করা ফাইলগুলির কী হবে?",
    "They keep working: the portal looks in Supabase first and then in the second storage. To free Supabase space use **Move existing large files to the second storage**, which copies each file, checks its size and only then removes the original. Make a backup first.": "সেগুলি আগের মতোই কাজ করবে: পোর্টাল আগে Supabase-এ, তারপর দ্বিতীয় সংরক্ষণে খোঁজে। Supabase-এ জায়গা খালি করতে **Move existing large files to the second storage** ব্যবহার করুন; এটি প্রতিটি ফাইল কপি করে, আকার মিলিয়ে দেখে, তারপরই মূল ফাইল সরায়। আগে একটি ব্যাকআপ নিন।",
    "What if the second file storage cannot be reached?": "দ্বিতীয় ফাইল সংরক্ষণে পৌঁছানো না গেলে কী হবে?",
    "New uploads fall back to Supabase so nothing is lost, and backups fall back to the database. Files that already live in the second storage cannot be opened until it is reachable again.": "নতুন আপলোড Supabase-এ চলে যায় যাতে কিছু হারায় না, আর ব্যাকআপ ডাটাবেসে রাখা হয়। যেসব ফাইল আগেই দ্বিতীয় সংরক্ষণে আছে সেগুলি সেটি আবার পাওয়া না যাওয়া পর্যন্ত খোলা যাবে না।",
    "##### ☁️ Second file storage (Backblaze B2 or Cloudflare R2)": "##### ☁️ দ্বিতীয় ফাইল সংরক্ষণ (Backblaze B2 বা Cloudflare R2)",
    "No second file storage is connected. Backblaze B2 or Cloudflare R2 (10 GB free each) can hold big files, so the Supabase Free limits are not hit as departments add materials.": "কোনো দ্বিতীয় ফাইল সংরক্ষণ সংযুক্ত নেই। Backblaze B2 বা Cloudflare R2 (প্রতিটি ১০ GB বিনামূল্যে) বড় ফাইল রাখতে পারে, ফলে বিভাগগুলি সামগ্রী যোগ করলেও Supabase Free-র সীমা পূর্ণ হয় না।",
    "How to connect a second file storage": "দ্বিতীয় ফাইল সংরক্ষণ কীভাবে সংযুক্ত করবেন",
    "Create a free Backblaze account (the first 10 GB is free).": "একটি বিনামূল্যের Backblaze অ্যাকাউন্ট তৈরি করুন (প্রথম ১০ GB বিনামূল্যে)।",
    "In the Backblaze console create a **private** bucket (for example `academia-files`). The bucket page shows its **Endpoint**, such as `s3.us-west-004.backblazeb2.com`.": "Backblaze কনসোলে একটি **ব্যক্তিগত (private)** বাকেট তৈরি করুন (যেমন `academia-files`)। বাকেটের পাতায় তার **Endpoint** দেখা যায়, যেমন `s3.us-west-004.backblazeb2.com`।",
    "Create an **application key** limited to that bucket with read and write access. Copy the **keyID** and the **applicationKey** at once: the key is shown only one time.": "শুধু ওই বাকেটের জন্য পড়া ও লেখার অনুমতিসহ একটি **অ্যাপ্লিকেশন কী** তৈরি করুন। **keyID** ও **applicationKey** সঙ্গে সঙ্গে কপি করুন: কী-টি মাত্র একবারই দেখানো হয়।",
    "In Streamlit **Secrets** add the four lines shown below, writing your endpoint with `https://` in front (never put them in GitHub).": "Streamlit **Secrets**-এ নিচের চারটি লাইন যোগ করুন, আপনার endpoint-এর আগে `https://` লিখে (এগুলি কখনও GitHub-এ রাখবেন না)।",
    "Add the line `boto3` to `requirements.txt`, then reboot the app and press **Test second storage**.": "`requirements.txt`-এ `boto3` লাইনটি যোগ করুন, তারপর অ্যাপ রিবুট করে **Test second storage** চাপুন।",
    "In the Cloudflare dashboard open **R2 Object Storage** and create a bucket (for example `academia-files`). Keep it **private**. Cloudflare asks for a payment method when R2 is activated.": "Cloudflare ড্যাশবোর্ডে **R2 Object Storage** খুলে একটি বাকেট তৈরি করুন (যেমন `academia-files`)। এটি **ব্যক্তিগত (private)** রাখুন। R2 চালু করার সময় Cloudflare একটি পেমেন্ট পদ্ধতি চায়।",
    "Create an **API token** with **Object Read & Write** permission limited to that bucket. Note the **Access Key ID**, the **Secret Access Key** and your **Account ID**.": "শুধু ওই বাকেটের জন্য **Object Read & Write** অনুমতিসহ একটি **API টোকেন** তৈরি করুন। **Access Key ID**, **Secret Access Key** ও আপনার **Account ID** লিখে রাখুন।",
    "In Streamlit **Secrets** add the four lines shown below (never put them in GitHub).": "Streamlit **Secrets**-এ নিচের চারটি লাইন যোগ করুন (এগুলি কখনও GitHub-এ রাখবেন না)।",
    "{1} is connected (bucket **{0}**). Records always stay in Supabase; files are routed by the settings below.": "{1} সংযুক্ত আছে (বাকেট **{0}**)। রেকর্ড সবসময় Supabase-এ থাকে; ফাইলগুলি নিচের সেটিংস অনুযায়ী ভাগ হয়।",
    "🔌 Test second storage": "🔌 দ্বিতীয় সংরক্ষণ পরীক্ষা করুন",
    "Where should NEW files be stored?": "নতুন ফাইল কোথায় সংরক্ষিত হবে?",
    "Big files only (recommended): small files stay in Supabase": "শুধু বড় ফাইল (প্রস্তাবিত): ছোট ফাইল Supabase-এ থাকে",
    "Every new file goes to the second storage": "প্রতিটি নতুন ফাইল দ্বিতীয় সংরক্ষণে যায়",
    "Keep using Supabase only (the second storage stays connected but unused)": "শুধু Supabase ব্যবহার করুন (দ্বিতীয় সংরক্ষণ সংযুক্ত থাকে কিন্তু ব্যবহৃত হয় না)",
    "Send files of at least this size (KB) to the second storage": "কমপক্ষে এই আকারের (KB) ফাইল দ্বিতীয় সংরক্ষণে পাঠান",
    "💾 Save storage settings": "💾 সংরক্ষণ সেটিংস সংরক্ষণ করুন",
    "Storage settings saved.": "সংরক্ষণ সেটিংস সংরক্ষিত হয়েছে।",
    "##### 📊 Storage usage": "##### 📊 সংরক্ষণ ব্যবহার",
    "The database figure is an estimate from the size of all records; the Supabase dashboard shows the exact value.": "ডাটাবেসের সংখ্যাটি সব রেকর্ডের আকার থেকে অনুমান; সঠিক মান Supabase ড্যাশবোর্ডে দেখা যায়।",
    "📊 Show storage usage": "📊 সংরক্ষণ ব্যবহার দেখান",
    "Measuring…": "মাপা হচ্ছে…",
    "##### 📦 Move existing large files to the second storage": "##### 📦 বিদ্যমান বড় ফাইল দ্বিতীয় সংরক্ষণে সরান",
    "Copies files already stored in Supabase to the second storage, checks that the copy has the same size, then removes the Supabase original. Make a backup first and run it in small batches.": "Supabase-এ থাকা ফাইল দ্বিতীয় সংরক্ষণে কপি করে, কপির আকার একই কি না যাচাই করে, তারপর Supabase-এর মূল ফাইল সরায়। আগে ব্যাকআপ নিন এবং ছোট ছোট ব্যাচে চালান।",
    "Move files of at least (KB)": "কমপক্ষে (KB) আকারের ফাইল সরান",
    "Files per batch": "প্রতি ব্যাচে ফাইল",
    "🚚 Move next batch": "🚚 পরের ব্যাচ সরান",
    "Moving files…": "ফাইল সরানো হচ্ছে…",
    "Moved {0} files ({1:.1f} MB). {2} more files still qualify.": "{0}টি ফাইল সরানো হয়েছে ({1:.1f} MB)। আরও {2}টি ফাইল যোগ্য আছে।",
    "Database records (estimate)": "ডাটাবেস রেকর্ড (অনুমান)",
    "Files in the primary store": "প্রাথমিক সংরক্ষণে ফাইল",
    "Files in the second storage": "দ্বিতীয় সংরক্ষণে ফাইল",
    "{0} is above 70% of its limit.": "{0} সীমার ৭০%-এর বেশি হয়ে গেছে।",
    "Largest 15 files": "সবচেয়ে বড় ১৫টি ফাইল",
    "Prepare this backup for download": "এই ব্যাকআপ ডাউনলোডের জন্য প্রস্তুত করুন",
    "A second file storage is connected: new backups are stored there as compressed files, so they no longer fill the database.": "একটি দ্বিতীয় ফাইল সংরক্ষণ সংযুক্ত: নতুন ব্যাকআপ সেখানে সংকুচিত ফাইল হিসেবে রাখা হয়, তাই ডাটাবেস আর ভরে না।",
    "🔍 Diagnose connection": "🔍 সংযোগ নির্ণয় করুন",
    "Press Diagnose connection to see which step fails.": "কোন ধাপে সমস্যা হচ্ছে দেখতে \"সংযোগ নির্ণয় করুন\" চাপুন।",
    "Open **Evidence Locker** to file minutes, circulars, reports, certificates and photographs for the year, tag each with the NAAC attribute it supports, and download a tagged ZIP for the IQAC.": "**প্রমাণ ভান্ডার** খুলে বছরের কার্যবিবরণী, বিজ্ঞপ্তি, প্রতিবেদন, শংসাপত্র ও ছবি জমা রাখুন, প্রতিটিতে সংশ্লিষ্ট NAAC অ্যাট্রিবিউটের ট্যাগ দিন, এবং IQAC-র জন্য ট্যাগ-করা ZIP নামান।",
    "What is the Evidence Locker?": "প্রমাণ ভান্ডার কী?",
    "A place for each department to file the documents behind its accreditation claims: minutes, circulars, event reports, certificates, photographs and data sheets. Tag each item with the NAAC attribute it supports and its academic year, then use **Coverage** to spot gaps and **Export** to download a tagged ZIP.": "প্রতিটি বিভাগের স্বীকৃতির দাবির পেছনের নথি জমা রাখার জায়গা: কার্যবিবরণী, বিজ্ঞপ্তি, অনুষ্ঠানের প্রতিবেদন, শংসাপত্র, ছবি ও তথ্যপত্র। প্রতিটিতে সংশ্লিষ্ট NAAC অ্যাট্রিবিউট ও শিক্ষাবর্ষের ট্যাগ দিন, তারপর ঘাটতি খুঁজতে **Coverage** এবং ট্যাগ-করা ZIP নামাতে **Export** ব্যবহার করুন।",
    "Who can see the Evidence Locker?": "প্রমাণ ভান্ডার কারা দেখতে পারেন?",
    "Only the faculty of that department and the administrator. Students cannot open it.": "শুধু সেই বিভাগের শিক্ষকরা এবং অ্যাডমিনিস্ট্রেটর। শিক্ষার্থীরা এটি খুলতে পারে না।",
    "Where are the locker files stored?": "ভান্ডারের ফাইল কোথায় সংরক্ষিত হয়?",
    "The details are records in Supabase. The files use the same routing as other files, so big ones go to the second file storage (Backblaze B2 or Cloudflare R2) automatically.": "বিবরণ Supabase-এ রেকর্ড হিসেবে থাকে। ফাইলগুলি অন্য ফাইলের মতোই ভাগ হয়, তাই বড় ফাইল নিজে থেকেই দ্বিতীয় ফাইল সংরক্ষণে (Backblaze B2 বা Cloudflare R2) যায়।",
    "Can the tags be changed?": "ট্যাগ কি বদলানো যায়?",
    "Yes. The administrator can edit the tag list at the bottom of the **Evidence Locker** page. The default list follows the draft NAAC attributes; change it when the final manual is published. Existing items keep their tags.": "হ্যাঁ। অ্যাডমিনিস্ট্রেটর **প্রমাণ ভান্ডার** পাতার নিচে ট্যাগের তালিকা সম্পাদনা করতে পারেন। ডিফল্ট তালিকা খসড়া NAAC অ্যাট্রিবিউট অনুসরণ করে; চূড়ান্ত ম্যানুয়াল প্রকাশিত হলে বদলে নিন। আগের আইটেম তাদের ট্যাগ রাখে।",
    "🗄️ Evidence Locker": "🗄️ প্রমাণ ভান্ডার",
    "{0} — keep minutes, circulars, reports, certificates and photos for IQAC, AQAR and the SSR in one tagged place": "{0} — IQAC, AQAR ও SSR-এর জন্য কার্যবিবরণী, বিজ্ঞপ্তি, প্রতিবেদন, শংসাপত্র ও ছবি এক ট্যাগ-করা জায়গায় রাখুন",
    "Only faculty of this department and the administrator can open the Evidence Locker.": "শুধু এই বিভাগের শিক্ষকরা এবং অ্যাডমিনিস্ট্রেটর প্রমাণ ভান্ডার খুলতে পারেন।",
    "File only what you are happy to keep for accreditation. Avoid documents with students' private details unless they are really needed.": "শুধু সেটুকুই জমা রাখুন যা স্বীকৃতির জন্য রাখতে চান। সত্যিই প্রয়োজন না হলে শিক্ষার্থীদের ব্যক্তিগত তথ্যযুক্ত নথি এড়িয়ে চলুন।",
    "📤 Add Evidence": "📤 প্রমাণ যোগ করুন",
    "🗂️ Browse & Manage": "🗂️ দেখুন ও পরিচালনা করুন",
    "🧭 Coverage": "🧭 কভারেজ",
    "📦 Export": "📦 রপ্তানি",
    "⚙️ Edit the tag list (administrator)": "⚙️ ট্যাগ তালিকা সম্পাদনা (অ্যাডমিনিস্ট্রেটর)",
    "One tag per line, shared by all departments. The default list follows the draft NAAC attributes; change it when the final manual is published. Existing items keep their tags.": "প্রতি লাইনে একটি ট্যাগ, সব বিভাগে একই। ডিফল্ট তালিকা খসড়া NAAC অ্যাট্রিবিউট অনুসরণ করে; চূড়ান্ত ম্যানুয়াল প্রকাশিত হলে বদলে নিন। আগের আইটেম তাদের ট্যাগ রাখে।",
    "Tags": "ট্যাগ",
    "💾 Save tags": "💾 ট্যাগ সংরক্ষণ",
    "↩️ Restore default tags": "↩️ ডিফল্ট ট্যাগ ফিরিয়ে আনুন",
    "Tags saved.": "ট্যাগ সংরক্ষিত হয়েছে।",
    "At most {0} files per item.": "প্রতি আইটেমে সর্বোচ্চ {0}টি ফাইল।",
    "Evidence saved.": "প্রমাণ সংরক্ষিত হয়েছে।",
    "Academic year": "শিক্ষাবর্ষ",
    "Date of the activity or document (optional)": "কার্যক্রম বা নথির তারিখ (ঐচ্ছিক)",
    "NAAC attribute / criterion tags": "NAAC অ্যাট্রিবিউট / ক্রাইটেরিয়ন ট্যাগ",
    "Tags help you find the item later and show which NAAC area it supports.": "ট্যাগ পরে আইটেমটি খুঁজতে সাহায্য করে এবং দেখায় এটি NAAC-র কোন ক্ষেত্রকে সমর্থন করে।",
    "Files": "ফাইল",
    "Or a shareable link (Google Drive etc.)": "অথবা শেয়ার-করা লিংক (Google Drive ইত্যাদি)",
    "⬆️ Save to the locker": "⬆️ ভান্ডারে সংরক্ষণ করুন",
    "Allowed: PDF, Word, PowerPoint, Excel, CSV, text, images, ZIP · max {0} MB per file, up to {1} files per item": "অনুমোদিত: PDF, Word, PowerPoint, Excel, CSV, টেক্সট, ছবি, ZIP · প্রতি ফাইল সর্বোচ্চ {0} MB, প্রতি আইটেমে {1}টি পর্যন্ত ফাইল",
    "Please enter a title.": "অনুগ্রহ করে একটি শিরোনাম লিখুন।",
    "Add at least one file or a link.": "অন্তত একটি ফাইল বা লিংক যোগ করুন।",
    "The link must start with http:// or https://": "লিংক http:// বা https:// দিয়ে শুরু হতে হবে।",
    "The locker is empty. Add your first document in the first tab.": "ভান্ডার খালি। প্রথম ট্যাবে আপনার প্রথম নথি যোগ করুন।",
    "All years": "সব বছর",
    "All tags": "সব ট্যাগ",
    "Tag": "ট্যাগ",
    "Search title or description": "শিরোনাম বা বিবরণে খুঁজুন",
    "{0} of {1} items shown. Newest first.": "{1}টির মধ্যে {0}টি আইটেম দেখানো হচ্ছে। নতুনগুলি আগে।",
    "Show more": "আরও দেখান",
    "Open link": "লিংক খুলুন",
    "Show {0} file(s)": "{0}টি ফাইল দেখান",
    "{0} could not be read.": "{0} পড়া যায়নি।",
    "✏️ Edit this item": "✏️ এই আইটেম সম্পাদনা করুন",
    "Remove files": "ফাইল সরান",
    "Add more files": "আরও ফাইল যোগ করুন",
    "Changes saved.": "পরিবর্তন সংরক্ষিত হয়েছে।",
    "🗑️ Delete this item": "🗑️ এই আইটেম মুছুন",
    "This permanently deletes the item and its files.": "এটি আইটেম ও তার ফাইলগুলি স্থায়ীভাবে মুছে ফেলবে।",
    "Confirm delete": "মোছা নিশ্চিত করুন",
    "**Number of items by tag and academic year**": "**ট্যাগ ও শিক্ষাবর্ষ অনুযায়ী আইটেমের সংখ্যা**",
    "No evidence yet in {0} for: {1}": "{0}-এ এখনও কোনো প্রমাণ নেই: {1}",
    "Every tag has at least one item in {0}.": "{0}-এ প্রতিটি ট্যাগে অন্তত একটি আইটেম আছে।",
    "Tags (leave empty for all)": "ট্যাগ (সব হলে ফাঁকা রাখুন)",
    "{0} items, {1} files, about {2}.": "{0}টি আইটেম, {1}টি ফাইল, প্রায় {2}।",
    "The selection is larger than {0} MB. Narrow it by year or tag.": "বাছাই {0} MB-এর বেশি। বছর বা ট্যাগ দিয়ে ছোট করুন।",
    "📦 Prepare ZIP": "📦 ZIP প্রস্তুত করুন",
    "Preparing…": "প্রস্তুত করা হচ্ছে…",
    "📥 Download evidence ZIP": "📥 প্রমাণ ZIP নামান",
    "{0} file(s) could not be read and were skipped.": "{0}টি ফাইল পড়া যায়নি এবং বাদ দেওয়া হয়েছে।",
    "Minutes / resolution": "কার্যবিবরণী / সিদ্ধান্ত",
    "Circular / notice": "বিজ্ঞপ্তি / নোটিস",
    "Event / activity report": "অনুষ্ঠান / কার্যক্রমের প্রতিবেদন",
    "Certificate / award": "শংসাপত্র / পুরস্কার",
    "Photographs": "ছবি",
    "Data sheet / statistics": "তথ্যপত্র / পরিসংখ্যান",
    "Policy / MoU": "নীতি / সমঝোতাপত্র",
    "Feedback / survey analysis": "মতামত / সমীক্ষা বিশ্লেষণ",
    "Publication / research": "প্রকাশনা / গবেষণা",
    "Other": "অন্যান্য",
    "Curriculum Design": "পাঠ্যক্রম নকশা",
    "Faculty Resources": "শিক্ষক সম্পদ",
    "Infrastructure": "পরিকাঠামো",
    "Financial Resources & Management": "আর্থিক সম্পদ ও ব্যবস্থাপনা",
    "Learning & Teaching": "শিখন ও শিক্ষণ",
    "Extended Curricular Engagement": "সম্প্রসারিত পাঠক্রমিক সম্পৃক্ততা",
    "Governance & Administration": "শাসন ও প্রশাসন",
    "Student Outcomes": "শিক্ষার্থীর অর্জন",
    "Research & Innovation Outcomes": "গবেষণা ও উদ্ভাবনের ফলাফল",
    "Sustainability & Green Initiatives": "স্থায়িত্ব ও সবুজ উদ্যোগ",
    "Uniqueness / Best Practice": "স্বাতন্ত্র্য / শ্রেষ্ঠ অনুশীলন",
    "General / Other": "সাধারণ / অন্যান্য",
    "6. Evidence Locker (documents)": "৬. প্রমাণ ভান্ডার (নথি)",
    "Documents filed": "জমা-দেওয়া নথি",
    "Files stored": "সংরক্ষিত ফাইল",
    "Tags with evidence": "প্রমাণসহ ট্যাগ",
    "Tags still empty": "এখনও ফাঁকা ট্যাগ",
    "Items by tag": "ট্যাগ অনুযায়ী আইটেম",
    "Items by document type": "নথির ধরন অনুযায়ী আইটেম",
    "In **Storage & Backup**, connect Google Drive as an off-site copy: backups are copied there automatically, so a problem at Supabase or the second storage cannot lose them.": "**সংরক্ষণ ও ব্যাকআপ**-এ Google Drive-কে অফ-সাইট কপি হিসেবে সংযুক্ত করুন: ব্যাকআপ সেখানে নিজে থেকেই কপি হয়, ফলে Supabase বা দ্বিতীয় সংরক্ষণে সমস্যা হলেও তা হারায় না।",
    "Why connect Google Drive as well?": "Google Drive-ও কেন সংযুক্ত করব?",
    "As an off-site safety copy. Backups (and, if you choose, Evidence Locker files or every file) are copied to a folder in a Google Drive, so a problem at Supabase or the second storage cannot lose them. It is read only when a file is missing everywhere else.": "অফ-সাইট নিরাপত্তা-কপি হিসেবে। ব্যাকআপ (এবং আপনি চাইলে প্রমাণ ভান্ডারের ফাইল বা সব ফাইল) একটি Google Drive-এর ফোল্ডারে কপি হয়, ফলে Supabase বা দ্বিতীয় সংরক্ষণে সমস্যা হলেও তা হারায় না। অন্য কোথাও ফাইল না পাওয়া গেলেই কেবল এটি পড়া হয়।",
    "Which Google account's space is used, and who can see the files?": "কোন Google অ্যাকাউন্টের জায়গা ব্যবহৃত হয়, আর ফাইল কারা দেখতে পারে?",
    "The account that signed in when the refresh token was created. The portal asks only for the drive.file permission, so it can see only the folder and files it created itself, never the rest of that Drive. Use an account the department controls, such as an official college account.": "রিফ্রেশ টোকেন তৈরির সময় যে অ্যাকাউন্টে সাইন-ইন করা হয়েছিল সেটির। পোর্টাল শুধু drive.file অনুমতি চায়, তাই এটি নিজের তৈরি ফোল্ডার ও ফাইলই দেখতে পায়, ওই Drive-এর বাকি কিছু নয়। বিভাগ নিয়ন্ত্রণ করে এমন অ্যাকাউন্ট (যেমন কলেজের অফিসিয়াল অ্যাকাউন্ট) ব্যবহার করুন।",
    "Why must the Google app be published, and what if the authorisation stops working?": "Google অ্যাপ কেন প্রকাশ (publish) করতে হবে, আর অনুমোদন কাজ বন্ধ করলে কী হবে?",
    "If the OAuth consent screen stays in 'Testing', Google ends the authorisation after 7 days; setting it to 'In production' for your own use avoids that. If it still stops, the portal keeps working on Supabase and the second storage, copies to Drive pause and the panel shows the error. Create a new refresh token with `get_drive_token.py` and replace the secret.": "OAuth সম্মতি-পর্দা 'Testing'-এ থাকলে Google ৭ দিন পর অনুমোদন শেষ করে দেয়; নিজের ব্যবহারের জন্য 'In production' করলে তা হয় না। তবু বন্ধ হলে পোর্টাল Supabase ও দ্বিতীয় সংরক্ষণে চলতে থাকে, Drive-এ কপি থেমে যায় এবং প্যানেলে ত্রুটি দেখায়। `get_drive_token.py` দিয়ে নতুন রিফ্রেশ টোকেন তৈরি করে সিক্রেটটি বদলে দিন।",
    "##### 🛡️ Off-site copy (Google Drive)": "##### 🛡️ অফ-সাইট কপি (Google Drive)",
    "No off-site copy is connected. Google Drive can keep a second copy of your backups (and, if you choose, of Evidence Locker files or every file), so a problem at Supabase or the second storage cannot lose your data.": "কোনো অফ-সাইট কপি সংযুক্ত নেই। Google Drive আপনার ব্যাকআপের (এবং আপনি চাইলে প্রমাণ ভান্ডারের ফাইল বা সব ফাইলের) একটি দ্বিতীয় কপি রাখতে পারে, ফলে Supabase বা দ্বিতীয় সংরক্ষণে সমস্যা হলেও আপনার তথ্য হারায় না।",
    "How to connect Google Drive": "Google Drive কীভাবে সংযুক্ত করবেন",
    "In the Google Cloud Console create a project and switch on the **Google Drive API**.": "Google Cloud Console-এ একটি প্রকল্প তৈরি করে **Google Drive API** চালু করুন।",
    "Set up the **OAuth consent screen** (user type External), add the scope `.../auth/drive.file` and your Google account as a test user. Then set the publishing status to **In production**: if it stays in Testing, Google ends the authorisation after 7 days. The 'unverified app' warning is normal for your own use.": "**OAuth consent screen** তৈরি করুন (ব্যবহারকারীর ধরন External), `.../auth/drive.file` স্কোপ এবং আপনার Google অ্যাকাউন্টকে টেস্ট ব্যবহারকারী হিসেবে যোগ করুন। তারপর publishing status **In production** করুন: Testing-এ থাকলে Google ৭ দিন পর অনুমোদন শেষ করে দেয়। নিজের ব্যবহারে 'unverified app' সতর্কতা স্বাভাবিক।",
    "Create an **OAuth client ID** of type **Desktop app** and copy the **Client ID** and the **Client secret**.": "**Desktop app** ধরনের একটি **OAuth client ID** তৈরি করুন এবং **Client ID** ও **Client secret** কপি করুন।",
    "On your own computer run `python get_drive_token.py` (supplied with the portal), paste the Client ID and Client secret, sign in with the Google account whose Drive space you want to use, and copy the **refresh token** it prints.": "আপনার নিজের কম্পিউটারে `python get_drive_token.py` (পোর্টালের সঙ্গে দেওয়া) চালান, Client ID ও Client secret পেস্ট করুন, যে Google অ্যাকাউন্টের Drive-এর জায়গা ব্যবহার করতে চান তাতে সাইন-ইন করুন, এবং যে **refresh token** ছাপা হবে তা কপি করুন।",
    "In Streamlit **Secrets** add the three lines shown below, then reboot the app and press **Test Google Drive**.": "Streamlit **Secrets**-এ নিচের তিনটি লাইন যোগ করুন, তারপর অ্যাপ রিবুট করে **Test Google Drive** চাপুন।",
    "{0} is connected (folder **{1}**). It keeps an extra copy and is read only when a file is missing everywhere else.": "{0} সংযুক্ত আছে (ফোল্ডার **{1}**)। এটি একটি অতিরিক্ত কপি রাখে এবং অন্য কোথাও ফাইল না পাওয়া গেলেই কেবল পড়া হয়।",
    "🔌 Test Google Drive": "🔌 Google Drive পরীক্ষা করুন",
    "🔍 Diagnose Google Drive": "🔍 Google Drive নির্ণয় করুন",
    "What should be copied to Google Drive?": "Google Drive-এ কী কপি হবে?",
    "Copy nothing to Google Drive": "Google Drive-এ কিছুই কপি করবেন না",
    "Backups only (recommended)": "শুধু ব্যাকআপ (প্রস্তাবিত)",
    "Backups and Evidence Locker files": "ব্যাকআপ ও প্রমাণ ভান্ডারের ফাইল",
    "Every file: backups, materials, answer uploads and evidence": "প্রতিটি ফাইল: ব্যাকআপ, সামগ্রী, উত্তরপত্রের আপলোড ও প্রমাণ",
    "💾 Save off-site copy settings": "💾 অফ-সাইট কপি সেটিংস সংরক্ষণ করুন",
    "Off-site copy settings saved.": "অফ-সাইট কপি সেটিংস সংরক্ষিত হয়েছে।",
    "🔄 Copy missing files to Google Drive now": "🔄 অনুপস্থিত ফাইল এখনই Google Drive-এ কপি করুন",
    "Copying…": "কপি করা হচ্ছে…",
    "Copied {0} files ({1:.1f} MB). {2} more files are waiting.": "{0}টি ফাইল কপি হয়েছে ({1:.1f} MB)। আরও {2}টি ফাইল অপেক্ষায়।",
    "Recent problems copying to Google Drive": "Google Drive-এ কপি করার সাম্প্রতিক সমস্যা",
    "VISITORS": "দর্শনার্থী",
    "Thank you for visiting Academia!": "Academia-তে আসার জন্য ধন্যবাদ!",
}

# Guide and FAQ strings that were still showing in English
BN.update({
    'In **Study Materials**, use the filters and search box to find materials, then open **🔍 Preview Material** to read supported files without downloading them first.':
        '**অধ্যয়ন সামগ্রী** পাতায় ফিল্টার ও সার্চ বক্স দিয়ে সামগ্রী খুঁজুন, তারপর **🔍 সামগ্রী প্রিভিউ দেখুন** খুলে সমর্থিত ফাইল ডাউনলোড না করেই পড়ুন।',
    'In the PDF preview, use **📸 Save page screenshot(s)** to select one or more pages and save them as PNG images. A single page downloads as a PNG; multiple pages are provided in a ZIP file.':
        'PDF প্রিভিউতে **📸 Save page screenshot(s)** দিয়ে এক বা একাধিক পৃষ্ঠা বেছে PNG ছবি হিসেবে সংরক্ষণ করুন। একটি পৃষ্ঠা PNG হিসেবে ডাউনলোড হয়; একাধিক পৃষ্ঠা ZIP ফাইলে পাওয়া যায়।',
    'Use **🔎 Find a Chapter or Topic Inside Books & Materials** to search indexed books and notes by keyword and jump to a matching page.':
        '**🔎 Find a Chapter or Topic Inside Books & Materials** দিয়ে ইনডেক্স করা বই ও নোটে কিওয়ার্ড লিখে খুঁজুন এবং মিল পাওয়া পৃষ্ঠায় সরাসরি যান।',
    'Open **✨ Summarise, Illustrate & Examples** on a material, choose a chapter or page range, and generate a summary, conceptual illustration and worked examples. You can download the study guide as a Markdown file.':
        'কোনো সামগ্রীতে **✨ সারসংক্ষেপ, চিত্র ও উদাহরণ** খুলুন, একটি অধ্যায় বা পৃষ্ঠার পরিসর বেছে নিন এবং সারসংক্ষেপ, ধারণাভিত্তিক চিত্র ও সমাধান করা উদাহরণ তৈরি করুন। স্টাডি গাইডটি Markdown ফাইল হিসেবে ডাউনলোড করা যায়।',
    'If a book is marked **Digital Copy** in the Department Library, use its chapter-search option to explore the linked digital material.':
        'বিভাগীয় গ্রন্থাগারে কোনো বইয়ে **Digital Copy** লেখা থাকলে, অধ্যায় খোঁজার বিকল্পটি দিয়ে সংযুক্ত ডিজিটাল সামগ্রীটি দেখুন।',
    '**Question Creator:** add questions with a number, marks, type, question prompt and answer key. Marks can be entered in half-mark steps; the portal displays marks to one decimal place.':
        '**প্রশ্ন তৈরি:** নম্বর (question number), পূর্ণমান, ধরন, প্রশ্ন ও উত্তরসূত্র দিয়ে প্রশ্ন যোগ করুন। আধ নম্বরের ধাপে মান দেওয়া যায়; পোর্টালে নম্বর এক দশমিক স্থান পর্যন্ত দেখানো হয়।',
    'For scanned or text-based question papers, use **📄 Smart PDF / Scanned Image Importer**. Upload a PDF, PNG or JPG and press **🚀 Process & Import Questions**.':
        'স্ক্যান করা বা টেক্সট-ভিত্তিক প্রশ্নপত্রের জন্য **📄 Smart PDF / Scanned Image Importer** ব্যবহার করুন। PDF, PNG বা JPG আপলোড করে **🚀 প্রক্রিয়া করে প্রশ্ন আমদানি করুন** চাপুন।',
    'OCR is not always accurate, especially for mathematical expressions. Compare the extracted text with the original page images, correct the editable text, and write important equations in LaTeX before previewing and importing the detected questions.':
        'OCR সবসময় নির্ভুল হয় না, বিশেষ করে গাণিতিক রাশির ক্ষেত্রে। প্রশ্ন আমদানির আগে নিষ্কাশিত লেখা মূল পৃষ্ঠার ছবির সঙ্গে মিলিয়ে নিন, ভুল সংশোধন করুন এবং গুরুত্বপূর্ণ সমীকরণ LaTeX-এ লিখুন; তারপর শনাক্ত প্রশ্নগুলি প্রিভিউ করে আমদানি করুন।',
    'Use **Preview questions detected** to check the question and subquestion divisions before adding them to the question bank. Do not rely on OCR output without checking the original scan.':
        'প্রশ্ন ভান্ডারে যোগ করার আগে **Preview questions detected** দিয়ে প্রশ্ন ও উপ-প্রশ্নের বিভাজন যাচাই করুন। মূল স্ক্যান না মিলিয়ে OCR-এর ফলের উপর ভরসা করবেন না।',
    '**Tests:** create a test — choose its questions, opening and closing time, and time limit — and publish it.':
        '**পরীক্ষা:** প্রশ্ন বেছে নিন, শুরু ও শেষের সময় এবং সময়সীমা ঠিক করে পরীক্ষা তৈরি করুন, তারপর প্রকাশ করুন।',
    'Use the **Feedback Survey → Results & Action Taken** page to review student feedback and record departmental action. Use **NAAC Evidence** for the academic-year summary and **Evidence Locker** to organise supporting documents by attribute and year.':
        'প্রতিটি প্রশ্নে **Course Outcome(s)** (যেমন CO1, CO2) যোগ করুন। তাহলে **বিশ্লেষণ → 🎯 CO অর্জন** দেখাবে প্রতিটি আউটকাম কতটা অর্জিত হয়েছে।',
    'Yes. In the preview of a material, open **📸 Save page screenshot(s)**, choose one or more pages and save them. One page downloads as a PNG; multiple pages are packaged in a ZIP file.':
        'হ্যাঁ। সামগ্রীর প্রিভিউতে **📸 Save page screenshot(s)** খুলে এক বা একাধিক পৃষ্ঠা বেছে সংরক্ষণ করুন। একটি পৃষ্ঠা PNG হিসেবে ডাউনলোড হয়; একাধিক পৃষ্ঠা ZIP ফাইলে দেওয়া হয়।',
    'Do I need to download a study material before reading it?':
        'অধ্যয়ন সামগ্রী পড়ার আগে কি ডাউনলোড করতেই হবে?',
    'No. Open **🔍 Preview Material** to view supported PDFs, images and other previewable files in the portal. If a file type cannot be previewed, use its download option.':
        'না। **🔍 সামগ্রী প্রিভিউ দেখুন** খুলে সমর্থিত PDF, ছবি ও অন্যান্য প্রিভিউযোগ্য ফাইল পোর্টালেই দেখুন। কোনো ধরনের ফাইল প্রিভিউ না হলে ডাউনলোড বিকল্পটি ব্যবহার করুন।',
    'Why can I not find a chapter in a book?':
        'বইয়ের কোনো অধ্যায় খুঁজে পাচ্ছি না কেন?',
    'Chapter search works on indexed materials. Ask your teacher to index the uploaded material or add a chapter outline to a Google Drive book. Search with a short topic or keyword.':
        'অধ্যায় খোঁজা কেবল ইনডেক্স করা সামগ্রীতে কাজ করে। আপনার শিক্ষককে আপলোড করা সামগ্রীটি ইনডেক্স করতে বা Google Drive-এর বইয়ে অধ্যায়ের রূপরেখা যোগ করতে বলুন। ছোট বিষয়নাম বা কিওয়ার্ড দিয়ে খুঁজুন।',
    'Can I use the AI study guide for any chapter?':
        'যে কোনো অধ্যায়ের জন্য কি AI স্টাডি গাইড ব্যবহার করা যায়?',
    "Open a material and choose **✨ Summarise, Illustrate & Examples**. Select a chapter or page range and generate the guide. Availability and the level of AI assistance depend on the portal's AI configuration; without the AI key, a basic text extract may be shown.":
        'কোনো সামগ্রী খুলে **✨ সারসংক্ষেপ, চিত্র ও উদাহরণ** বেছে নিন। অধ্যায় বা পৃষ্ঠার পরিসর বেছে গাইড তৈরি করুন। গাইড পাওয়া যাবে কি না এবং AI কতটা সাহায্য করবে, তা পোর্টালের AI ব্যবস্থার উপর নির্ভর করে; AI কী না থাকলে শুধু মূল লেখার সাধারণ অংশবিশেষ দেখানো হতে পারে।',
    'How do I import questions from a scanned question paper?':
        'স্ক্যান করা প্রশ্নপত্র থেকে প্রশ্ন কীভাবে আমদানি করব?',
    'Open **Question Creator → Smart PDF / Scanned Image Importer**, upload a text-based or scanned PDF, PNG or JPG, set the default marks and question type, and press **🚀 Process & Import Questions**. Review the extracted text and original page images, correct errors, then use **Preview questions detected** before importing.':
        '**প্রশ্ন তৈরি → Smart PDF / Scanned Image Importer** খুলুন, টেক্সট-ভিত্তিক বা স্ক্যান করা PDF, PNG বা JPG আপলোড করুন, ডিফল্ট নম্বর ও প্রশ্নের ধরন ঠিক করে **🚀 প্রক্রিয়া করে প্রশ্ন আমদানি করুন** চাপুন। নিষ্কাশিত লেখা ও মূল পৃষ্ঠার ছবি মিলিয়ে ভুল সংশোধন করুন, তারপর আমদানির আগে **Preview questions detected** ব্যবহার করুন।',
    'Why are mathematical symbols or equations incorrect after OCR?':
        'OCR করার পর গাণিতিক চিহ্ন বা সমীকরণ ভুল আসে কেন?',
    'OCR may misread mathematical notation, especially in scanned or low-quality papers. The original uploaded page image is the authoritative reference. Correct the extracted text before importing and write important expressions in LaTeX, for example `\\(\\sin^2 x\\)`, `\\(\\frac{x^3}{3!}\\)` or `$$\\frac{dy}{dx}=x^2$$`. Always verify equations against the scan.':
        'OCR গাণিতিক সংকেত ভুল পড়তে পারে, বিশেষ করে স্ক্যান করা বা নিম্নমানের প্রশ্নপত্রে। আপলোড করা মূল পৃষ্ঠার ছবিটিই নির্ভরযোগ্য সূত্র। আমদানির আগে নিষ্কাশিত লেখা সংশোধন করুন এবং গুরুত্বপূর্ণ রাশি LaTeX-এ লিখুন, যেমন `\\(\\sin^2 x\\)`, `\\(\\frac{x^3}{3!}\\)` বা `$$\\frac{dy}{dx}=x^2$$`। সমীকরণ সবসময় স্ক্যানের সঙ্গে মিলিয়ে নিন।',
    'Can I edit the questions detected by the importer?':
        'ইমপোর্টারে শনাক্ত হওয়া প্রশ্নগুলি কি সংশোধন করা যায়?',
    'Yes. Correct the editable extracted question-paper text, then press **Preview questions detected** to inspect the question and subquestion divisions. Make corrections before importing them into the question bank.':
        'হ্যাঁ। নিষ্কাশিত প্রশ্নপত্রের সম্পাদনযোগ্য লেখাটি সংশোধন করুন, তারপর **Preview questions detected** চেপে প্রশ্ন ও উপ-প্রশ্নের বিভাজন দেখে নিন। প্রশ্ন ভান্ডারে আমদানির আগেই সংশোধন সেরে ফেলুন।',
    'Why are marks displayed with one decimal place?':
        'নম্বর এক দশমিক স্থান পর্যন্ত দেখানো হয় কেন?',
    'The portal displays marks to one decimal place (for example 1.0, 1.5 or 2.0) for clarity. This is a display format; it does not change the stored marks or assessment calculations.':
        'স্পষ্টতার জন্য পোর্টালে নম্বর এক দশমিক স্থান পর্যন্ত দেখানো হয় (যেমন 1.0, 1.5 বা 2.0)। এটি শুধু দেখানোর ধরন; সংরক্ষিত নম্বর বা মূল্যায়নের হিসাব এতে বদলায় না।',
    'How do I save selected pages from an uploaded PDF?':
        'আপলোড করা PDF থেকে নির্বাচিত পৃষ্ঠাগুলি আমি কীভাবে সংরক্ষণ করব?',
    'Open **Study Materials & Syllabus**, preview the PDF, then expand **📸 Save page screenshot(s)**. Select the required page or pages and download the PNG image or ZIP file.':
        '**Study Materials & Syllabus** খুলে PDF-টি প্রিভিউ করুন, তারপর **📸 Save page screenshot(s)** প্রসারিত করুন। প্রয়োজনীয় পৃষ্ঠা বেছে PNG ছবি বা ZIP ফাইল ডাউনলোড করুন।',
    'What is the difference between NAAC Evidence and the Evidence Locker?':
        'NAAC প্রমাণ এবং প্রমাণ ভান্ডারের মধ্যে পার্থক্য কী?',
    '**NAAC Evidence** compiles a year-wise summary from records already held in the portal and can be downloaded as a PDF or CSV ZIP. **Evidence Locker** is where faculty store supporting documents such as minutes, circulars, reports, certificates and photographs, tagged by attribute and academic year.':
        '**NAAC প্রমাণ** পোর্টালে আগে থেকে থাকা রেকর্ড থেকে বছরভিত্তিক সারসংক্ষেপ তৈরি করে, যা PDF বা CSV ZIP হিসেবে ডাউনলোড করা যায়। **প্রমাণ ভান্ডার**-এ শিক্ষকেরা সভার কার্যবিবরণী, বিজ্ঞপ্তি, প্রতিবেদন, শংসাপত্র ও আলোকচিত্রের মতো সহায়ক নথি NAAC অ্যাট্রিবিউট ও শিক্ষাবর্ষ অনুযায়ী ট্যাগ করে রাখেন।',
})


BN.update({
    "Grievance submitted. Copy and keep this reference number:": "অভিযোগ জমা হয়েছে। এই রেফারেন্স নম্বরটি কপি করে রেখে দিন:",
    "I have saved it": "আমি সংরক্ষণ করেছি",
    "🔎 Track a grievance by reference number": "🔎 রেফারেন্স নম্বর দিয়ে অভিযোগের অবস্থা দেখুন",
    "Reference number": "রেফারেন্স নম্বর",
    "No grievance with this reference number in this department.": "এই বিভাগে এই রেফারেন্স নম্বরের কোনো অভিযোগ নেই।",
    "No response yet.": "এখনও কোনো উত্তর দেওয়া হয়নি।",
})

BN.update({
    "Full name (printed on report cards and certificates)": "পুরো নাম (রিপোর্ট কার্ড ও শংসাপত্রে ছাপা হবে)",
    "💾 Save full name": "💾 পুরো নাম সংরক্ষণ করুন",
    "Full name saved.": "পুরো নাম সংরক্ষিত হয়েছে।",
})

BN_PATTERNS = [
    (re.compile(r"Password must be at least (\d+) characters\."), "পাসওয়ার্ড কমপক্ষে \\1টি অক্ষরের হতে হবে।"),
    (re.compile(r"Too many failed attempts\. Try again in (\d+) minute\(s\)\."), "অনেকবার ভুল হয়েছে। \\1 মিনিট পরে আবার চেষ্টা করুন।"),
    (re.compile(r"Q(.+): '(.+)' is larger than (\d+) MB and was ignored\."), "প্রশ্ন \\1: '\\2' ফাইলটি \\3 MB-এর চেয়ে বড়, তাই বাদ দেওয়া হয়েছে।"),
    (re.compile(r"Saved Question (.+) \((.+) marks\)\."), "প্রশ্ন \\1 সংরক্ষিত হয়েছে (\\2 নম্বর)।"),
    (re.compile(r"Updated Question (.+)\."), "প্রশ্ন \\1 হালনাগাদ হয়েছে।"),
    (re.compile(r"Deleted Question (.+)\."), "প্রশ্ন \\1 মুছে ফেলা হয়েছে।"),
    (re.compile(r"Imported (\d+) questions \((.+) marks each\) — review their numbers and marks below\."), "\\1টি প্রশ্ন আমদানি হয়েছে (প্রতিটি \\2 নম্বর) — নিচে তাদের নম্বর-ক্রম ও মান দেখে নিন।"),
    (re.compile(r"✅ Finalised (.+) — report card generated\."), "✅ \\1 চূড়ান্ত হয়েছে — রিপোর্ট কার্ড তৈরি হয়েছে।"),
    (re.compile(r"Progress saved for (.+)\."), "\\1-এর অগ্রগতি সংরক্ষিত হয়েছে।"),
]

DEPT_BN = {
    "Bengali": "বাংলা",
    "English": "ইংরেজি",
    "Philosophy": "দর্শন",
    "Political Science": "রাষ্ট্রবিজ্ঞান",
    "History": "ইতিহাস",
    "Geography": "ভূগোল",
    "Sanskrit": "সংস্কৃত",
    "Economics": "অর্থনীতি",
    "Sociology": "সমাজবিজ্ঞান",
    "Education": "শিক্ষাবিজ্ঞান",
    "Physical Education": "শারীরিক শিক্ষা",
    "Physics": "পদার্থবিদ্যা",
    "Chemistry": "রসায়নবিদ্যা",
    "Mathematics": "গণিত",
    "Electronics": "ইলেকট্রনিক্স",
    "Computer Science": "কম্পিউটার বিজ্ঞান",
    "Botany": "উদ্ভিদবিদ্যা",
    "Zoology": "প্রাণিবিদ্যা",
    "Food & Nutrition": "খাদ্য ও পুষ্টিবিজ্ঞান",
    "Commerce": "বাণিজ্য",
    "Library Science": "গ্রন্থাগার বিজ্ঞান",
}


# ======================================================================
# I18N — English / Bengali interface text.
# ======================================================================
LANGS = {"en": "English", "bn": "বাংলা"}


def lang():
    return st.session_state.get("lang", DEFAULT_LANGUAGE)


def tr(text):
    """Translate a plain string (exact match first, then regex patterns). Unknown text stays English."""
    if lang() != "bn" or not isinstance(text, str):
        return text
    if text in BN:
        return BN[text]
    for rx, out in BN_PATTERNS:
        m = rx.match(text)
        if m:
            return m.expand(out)
    return text


def _loc(arg):
    """Arguments that are department names / known labels are shown in the active language too."""
    if lang() == "bn" and isinstance(arg, str):
        return DEPT_BN.get(arg) or BN.get(arg, arg)
    return arg


def trf(template, *args):
    """Translate a template containing {0}, {1}... placeholders, then fill in the values."""
    tpl = BN.get(template, template) if lang() == "bn" else template
    args = tuple(_loc(a) for a in args)
    try:
        return tpl.format(*args)
    except (IndexError, KeyError, ValueError):
        return template.format(*args)


def dname(dept):
    """Department name for display."""
    return DEPT_BN.get(dept, dept) if lang() == "bn" and dept else dept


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


class TieredBackend:
    """Records (JSON) and the audit log always live in the primary backend (Supabase / local disk).
    FILES are routed: big files (or all new files, or none) go to the second file storage (Backblaze B2 / Cloudflare R2) according to
    the admin's settings. An optional MIRROR (Google Drive) keeps an OFF-SITE COPY of backups and, if chosen, of Evidence Locker files
    or of every file. Reads look in the primary store, then the second store, and only as a last resort in the mirror; an overwritten
    file is removed from the other stores so only one live copy exists. Nothing here may ever stop the portal from working:
    problems with the second store or the mirror are absorbed (and noted for the admin)."""

    def __init__(self, primary, second=None, mirror=None):
        self.primary, self.second, self.mirror = primary, second, mirror
        self._pol, self.mirror_errors = None, []

    def __getattr__(self, name):
        if name in ("primary", "second", "mirror", "_pol", "mirror_errors"):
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

    def get_file(self, key):
        data = self.primary.get_file(key)
        err = None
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
        if data is None and err is not None:
            raise err
        return data

    def delete_file(self, key):
        self._quiet(self.primary.delete_file, key)
        for store in (self.second, self.mirror):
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
        for store in (self.primary, self.second, self.mirror):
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
    return copied, nbytes, errors, max(0, len(todo) - copied)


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
    return db, files


@st.cache_resource
def _make_backend():
    url, key = _secret("SUPABASE_URL"), _secret("SUPABASE_SERVICE_KEY")
    primary = SupabaseBackend(str(url), str(key)) if url and key else LocalBackend(DATA_DIR)
    second, mirror = second_store_from_secrets(), drive_store_from_secrets()
    return TieredBackend(primary, second, mirror) if (second is not None or mirror is not None) else primary


def backend():
    return _make_backend()


def doc_get(key, default=None):
    return backend().get(key, default)


def doc_put(key, data):
    backend().put(key, data)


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


# ======================================================================
# REPORT — Official report-card PDF (ReportLab).
# ======================================================================
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/Nirmala.ttc",                      # Windows: Latin + Bengali/Devanagari
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",   # Linux (fonts-freefont-ttf): Latin + Bengali
    "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def _register_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont("PortalSans", path, subfontIndex=0) if path.endswith(".ttc") else TTFont("PortalSans", path))
                return "PortalSans", True
            except Exception:
                continue
    return "Helvetica", False


# ---- LaTeX in report cards: $...$ and $$...$$ are drawn as real maths (free: matplotlib mathtext / KaTeX) ----
_MATH_RX = re.compile(r"\$\$(.+?)\$\$|\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)", re.S)


def _split_math(text):
    """Split text into [('text'|'inline'|'display', value)]. A lone $ (e.g. a price or a typo) stays plain text."""
    text = str(text if text is not None else "")
    out, pos = [], 0
    for m in _MATH_RX.finditer(text):
        if m.start() > pos:
            out.append(("text", text[pos:m.start()]))
        out.append(("display", m.group(1).strip()) if m.group(1) is not None else ("inline", m.group(2)))
        pos = m.end()
    if pos < len(text):
        out.append(("text", text[pos:]))
    return out


def _truncate_math(text, limit):
    """Shorten text to about `limit` characters without ever cutting a formula in half. -> (parts, was_cut)
    A formula is drawn compactly, so it is counted as a few characters only (not its LaTeX length)."""
    parts = _split_math(text)
    cost = lambda kind, val: len(val) if kind == "text" else (25 if kind == "display" else 8)
    if any(k != "text" for k, _ in parts):
        limit += 45        # a question with formulas gets a little more room so its equation is not dropped
    if sum(cost(k, v) for k, v in parts) <= limit:
        return parts, False
    out, used = [], 0
    for kind, val in parts:
        c = cost(kind, val)
        if kind == "text":
            room = limit - used
            if c <= room:
                out.append((kind, val))
                used += c
            else:
                out.append((kind, val[:max(room, 0)].rstrip()))
                return out, True
        else:
            if out and used + c > limit:
                return out, True
            out.append((kind, val))
            used += c
    return out, False


def _mathtext_ready(tex):
    """Map common LaTeX to what matplotlib's mathtext understands."""
    tex = tex.strip()
    for a, b in ((r"\dfrac", r"\frac"), (r"\tfrac", r"\frac"), (r"\displaystyle", ""), (r"\textstyle", ""),
                 (r"\text{", r"\mathrm{"), (r"\textbf{", r"\mathbf{"), (r"\operatorname{", r"\mathrm{"),
                 (r"\le ", r"\leq "), (r"\ge ", r"\geq "), (r"\ne ", r"\neq "), (r"\dots", r"\ldots"),
                 (r"\cdots", r"\ldots"), (r"\limits", ""), ("\n", " ")):
        tex = tex.replace(a, b)
    return tex


def _math_img_tag(tex, display, size_pt, tmpdir, cache, max_w):
    """Return a ReportLab <img/> tag for one formula, or None when it cannot be drawn (caller prints the raw LaTeX)."""
    key = (tex, display, size_pt, int(max_w))
    if key in cache:
        return cache[key]
    tag = None
    try:
        import numpy as np
        from matplotlib.font_manager import FontProperties
        from matplotlib.mathtext import MathTextParser
        from PIL import Image
        dpi = 300
        size = size_pt + (1.5 if display else 0)
        r = MathTextParser("agg").parse("$" + _mathtext_ready(tex) + "$", dpi, FontProperties(size=size))
        alpha = np.asarray(r.image, dtype=np.uint8)
        rgba = np.zeros(alpha.shape + (4,), dtype=np.uint8)
        rgba[..., 3] = alpha                                  # black ink, transparent paper
        path = os.path.join(tmpdir, f"m{len(cache)}.png")
        Image.fromarray(rgba, "RGBA").save(path)
        w, h, d = r.width * 72.0 / dpi, r.height * 72.0 / dpi, r.depth * 72.0 / dpi
        if w > max_w:
            k = max_w / w
            w, h, d = w * k, h * k, d * k
        tag = f'<img src="{path}" width="{w:.2f}" height="{h:.2f}" valign="{-d:.2f}"/>'
        if display:
            tag = "<br/>" + tag + "<br/>"
    except Exception:
        tag = None
    cache[key] = tag
    return tag


def _logo_path():
    return next((p for p in (BASE_DIR / n for n in LOGO_FILES) if p.exists()), None)


def _pdf_logo(size):
    """Page callback: draw the college logo in the top-left corner, inside a square of `size` points."""
    def draw(canvas, doc):
        path = _logo_path()
        if path:
            try:
                top = doc.pagesize[1] - doc.topMargin
                canvas.drawImage(str(path), doc.leftMargin, top - size, width=size, height=size,
                                 preserveAspectRatio=True, anchor="nw", mask="auto")
            except Exception:
                pass        # an unreadable logo file must not stop the PDF from being made
    return draw


def build_report_pdf(sub, dept):
    """Return the report card of a (finalised) submission as PDF bytes."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    font, unicode_ok = _register_font()

    def clean(text):
        text = str(text if text is not None else "")
        if not unicode_ok:
            text = text.encode("latin-1", "replace").decode("latin-1")
        return escape(text)

    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName=font, fontSize=18, leading=22, textColor=navy, alignment=1)
    sub_t = ParagraphStyle("s", fontName=font, fontSize=11, leading=14, textColor=violet, alignment=1)
    body = ParagraphStyle("b", fontName=font, fontSize=9, leading=12, autoLeading="max")
    h2 = ParagraphStyle("h", fontName=font, fontSize=11, leading=14, textColor=navy, spaceBefore=8, spaceAfter=4)

    t = totals(sub)
    _tmp = tempfile.TemporaryDirectory()
    _math_cache = {}

    def rich(text, max_w, limit=None):
        """Escape text for ReportLab and draw $...$ / $$...$$ as real maths images."""
        parts, cut = _truncate_math(text, limit) if limit else (_split_math(text), False)
        out = ""
        for kind, val in parts:
            if kind == "text":
                out += clean(val)
                continue
            img = _math_img_tag(val, kind == "display", 9, _tmp.name, _math_cache, max_w)
            out += img if img else clean(("$$" + val + "$$") if kind == "display" else ("$" + val + "$"))
        return out + ("…" if cut else "")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Report Card {sub['submission_id']}")
    story = [
        Paragraph(clean(INSTITUTION_NAME), title),
        Paragraph(clean(INSTITUTION_ADDRESS), ParagraphStyle("addr", parent=body, alignment=1, textColor=colors.grey)),
        Spacer(1, 1 * mm),
        Paragraph(f"Department of {clean(dept)}", sub_t),
        Spacer(1, 3 * mm),
        Paragraph("<b>OFFICIAL REPORT CARD</b>", ParagraphStyle("c", parent=sub_t, fontSize=14, textColor=navy)),
        Spacer(1, 5 * mm),
    ]

    info = [
        ["Student Name", clean(sub["student_name"]), "Roll No.", clean(sub["roll_no"])],
        ["Submission ID", clean(sub["submission_id"]), "Report ID", f"RC-{clean(sub['submission_id'])}"],
        ["Submitted", clean(sub["timestamp"]), "Evaluated", clean(sub.get("evaluated_at", "-"))],
        ["Evaluator", clean(person_name(dept, sub.get("evaluated_by", "-"), sub.get("evaluated_by_name"))), "Department", clean(dept)],
        ["Assessment", clean(sub.get("test_title") or "-"), "", ""],
    ]
    it = Table([[Paragraph(f"<b>{a}</b>" if i % 2 == 0 else a, body) for i, a in enumerate(row)] for row in info],
               colWidths=[30 * mm, 55 * mm, 28 * mm, 55 * mm])
    it.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#b9a8e8")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#efe9ff")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#efe9ff")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [it, Paragraph("Marks Statement", h2)]

    rows = [["Q.No", "Question / Topic", "Type", "Max", "Awarded", "Faculty Remark"]]
    for q in sub["paper"]:
        qid = str(q["id"])
        topic = rich(q["question"], 146, limit=110)
        if q.get("identifier"):
            topic = f"<b>{clean(q['identifier'])}</b><br/>{topic}"
        awarded = min(float(sub["marks"].get(qid, 0) or 0), float(q["max_marks"]))
        rows.append([
            Paragraph(clean(q["number"]), body), Paragraph(topic, body),
            Paragraph(clean(QUESTION_TYPES.get(q["type"], q["type"]).split(" ")[0]), body),
            f"{q['max_marks']:.1f}", f"{awarded:.1f}",
            Paragraph(rich(sub.get("remarks", {}).get(qid, ""), 112), body),
        ])
    rows.append(["", Paragraph("<b>TOTAL</b>", body), "", f"{t['max']:g}", f"{t['obtained']:g}", ""])
    mt = Table(rows, colWidths=[12 * mm, 58 * mm, 25 * mm, 12 * mm, 17 * mm, 46 * mm], repeatRows=1)
    mt.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#b9a8e8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f7f3ff")]),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#efe9ff")),
        ("ALIGN", (3, 0), (4, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [mt, Spacer(1, 5 * mm)]

    res_col = colors.HexColor("#0a8f5a") if t["passed"] else colors.HexColor("#c0143c")
    summ = Table([[
        Paragraph(f"<b>Total</b><br/>{t['obtained']:g} / {t['max']:g}", body),
        Paragraph(f"<b>Percentage</b><br/>{t['percent']:.2f}%", body),
        Paragraph(f"<b>Grade</b><br/>{clean(t['grade'])} ({clean(t['grade_desc'])})", body),
        Paragraph(f"<b>Result</b><br/><font color='{res_col.hexval()}'><b>{'PASS' if t['passed'] else 'FAIL'}</b></font>", body),
    ]], colWidths=[43 * mm] * 4)
    summ.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.2, violet), ("INNERGRID", (0, 0), (-1, -1), .4, violet),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f7f3ff")),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(summ)

    if sub.get("overall_feedback"):
        story += [Paragraph("Overall Feedback", h2), Paragraph(rich(sub["overall_feedback"], 470), body)]

    sig = Table([["", ""], ["Evaluator's Signature", "Head of Department"]], colWidths=[85 * mm, 85 * mm], rowHeights=[16 * mm, 6 * mm])
    sig.setStyle(TableStyle([("LINEABOVE", (0, 1), (0, 1), .6, colors.black), ("LINEABOVE", (1, 1), (1, 1), .6, colors.black),
                             ("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), 8),
                             ("ALIGN", (0, 0), (-1, -1), "CENTER")]))
    story += [Spacer(1, 12 * mm), sig, Spacer(1, 4 * mm),
              Paragraph("<i>This is a computer-generated report card issued after faculty evaluation was finalised.</i>",
                        ParagraphStyle("f", parent=body, fontSize=7, alignment=1, textColor=colors.grey))]
    try:
        doc.build(story, onFirstPage=_pdf_logo(22 * mm))
    finally:
        _tmp.cleanup()
    return buf.getvalue()


def build_report_html(sub, dept):
    """Bilingual (English / বাংলা) report card as a printable HTML page. Browsers draw Bengali correctly."""
    e = html_escape
    t = totals(sub)
    bn_dept = DEPT_BN.get(dept, "")

    def lab(en, bn):
        return f"{e(en)} <span class='bn'>/ {e(bn)}</span>"

    def rich(text, limit=None):
        """Escape text; wrap $...$ / $$...$$ so KaTeX (loaded below) draws them as real maths."""
        parts, cut = _truncate_math(text, limit) if limit else (_split_math(text), False)
        out = ""
        for kind, val in parts:
            if kind == "text":
                out += e(val)
            else:
                raw = ("$$" + val + "$$") if kind == "display" else ("$" + val + "$")
                out += f"<span class=\"tex{' disp' if kind == 'display' else ''}\" data-tex=\"{e(val)}\">{e(raw)}</span>"
        return out + ("…" if cut else "")

    info = [
        (lab("Student Name", "শিক্ষার্থীর নাম"), e(sub["student_name"]), lab("Roll No.", "রোল নং"), e(sub["roll_no"])),
        (lab("Submission ID", "জমার আইডি"), e(sub["submission_id"]), lab("Report ID", "রিপোর্ট আইডি"), "RC-" + e(sub["submission_id"])),
        (lab("Submitted", "জমা দেওয়ার সময়"), e(sub["timestamp"]), lab("Evaluated", "মূল্যায়নের সময়"), e(sub.get("evaluated_at", "-"))),
        (lab("Evaluator", "মূল্যায়নকারী"), e(person_name(dept, sub.get("evaluated_by", "-"), sub.get("evaluated_by_name"))), lab("Department", "বিভাগ"), e(dept) + (f" / {e(bn_dept)}" if bn_dept else "")),
        (lab("Assessment", "মূল্যায়নের নাম"), e(sub.get("test_title") or "-"), "", ""),
    ]
    info_rows = "".join(f"<tr><th>{a}</th><td>{b}</td><th>{c}</th><td>{d}</td></tr>" for a, b, c, d in info)

    rows = ""
    for q in sub["paper"]:
        qid = str(q["id"])
        got = min(float(sub["marks"].get(qid, 0) or 0), float(q["max_marks"]))
        topic = (f"<b>{e(q['identifier'])}</b><br>" if q.get("identifier") else "") + rich(q["question"], 160)
        rows += (f"<tr><td>{e(q['number'])}</td><td>{topic}</td><td>{e(q['type'].upper())}</td>"
                 f"<td class='c'>{q['max_marks']:.1f}</td><td class='c'>{got:.1f}</td><td>{rich(sub.get('remarks', {}).get(qid, ''))}</td></tr>")
    rows += (f"<tr class='tot'><td></td><td><b>{lab('TOTAL', 'মোট')}</b></td><td></td>"
             f"<td class='c'>{t['max']:g}</td><td class='c'>{t['obtained']:g}</td><td></td></tr>")
    result = "<b class='ok'>PASS / পাস</b>" if t["passed"] else "<b class='bad'>FAIL / ফেল</b>"
    feedback = (f"<h3>{lab('Overall Feedback', 'সামগ্রিক মন্তব্য')}</h3><p>{rich(sub['overall_feedback'])}</p>" if sub.get("overall_feedback") else "")

    logo, path = "", _logo_path()
    if path:        # embedded, so the downloaded file still shows it offline
        kind = "png" if path.suffix.lower() == ".png" else "jpeg"
        data = base64.b64encode(path.read_bytes()).decode()
        logo = f'<img class="logo" alt="College logo" src="data:image/{kind};base64,{data}">'

    return f"""<!DOCTYPE html><html lang="bn"><head><meta charset="utf-8">
<title>Report Card {e(sub['submission_id'])}</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/katex.min.css">
<style>
 .tex.disp {{ display:block; text-align:center; margin:4px 0; }}
 @page {{ size: A4; margin: 14mm; }}
 .head {{ position:relative; padding:0 90px; min-height:80px; }} .logo {{ position:absolute; left:0; top:0; width:80px; height:80px; object-fit:contain; object-position:left top; }}
 body {{ font-family: 'Noto Sans Bengali','Nirmala UI','Vrinda','Segoe UI',Arial,sans-serif; color:#1b0a3d; max-width:190mm; margin:0 auto; padding:10px; }}
 h1 {{ text-align:center; margin:0; font-size:22px; }} .addr {{ text-align:center; color:#666; font-size:12px; }}
 h2 {{ text-align:center; color:#7b2ff7; font-size:15px; margin:6px 0; }} h2.t {{ color:#1b0a3d; font-size:18px; margin:10px 0 14px; }}
 h3 {{ font-size:14px; margin:14px 0 4px; }} .bn {{ color:#444; font-weight:normal; }}
 table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin-bottom:10px; }}
 th,td {{ border:1px solid #b9a8e8; padding:5px 7px; vertical-align:top; text-align:left; }}
 .info th {{ background:#efe9ff; width:20%; }} .m th {{ background:#1b0a3d; color:#fff; }} .m tr.tot td {{ background:#efe9ff; }}
 .m th .bn {{ color:#e9e4ff; }} .c {{ text-align:center; }} .sum td {{ background:#f7f3ff; text-align:center; padding:10px; font-size:14px; }}
 .ok {{ color:#0a8f5a; }} .bad {{ color:#c0143c; }}
 .sig {{ display:flex; justify-content:space-between; margin-top:60px; font-size:12px; }} .sig div {{ width:44%; border-top:1px solid #000; text-align:center; padding-top:4px; }}
 .foot {{ text-align:center; color:#888; font-size:10.5px; margin-top:18px; }}
 .noprint {{ text-align:center; margin:10px; }} button {{ padding:8px 18px; font-size:14px; }}
 @media print {{ .noprint {{ display:none; }} }}
</style></head><body>
<div class="noprint"><button onclick="window.print()">🖨️ Print / Save as PDF</button></div>
<div class="head">{logo}
<h1>{e(INSTITUTION_NAME)} <span class="bn">/ প্রভু জগদ্বন্ধু কলেজ</span></h1>
<div class="addr">{e(INSTITUTION_ADDRESS)}</div>
<h2>Department of {e(dept)}{(" / " + e(bn_dept) + " বিভাগ") if bn_dept else ""}</h2>
</div>
<h2 class="t">OFFICIAL REPORT CARD <span class="bn">/ অফিসিয়াল রিপোর্ট কার্ড</span></h2>
<table class="info">{info_rows}</table>
<h3>{lab("Marks Statement", "নম্বরের বিবরণ")}</h3>
<table class="m"><tr><th>{lab("Q.No", "প্রশ্ন নং")}</th><th>{lab("Question / Topic", "প্রশ্ন / বিষয়")}</th><th>{lab("Type", "ধরন")}</th>
<th>{lab("Max", "পূর্ণমান")}</th><th>{lab("Awarded", "প্রাপ্ত")}</th><th>{lab("Faculty Remark", "শিক্ষকের মন্তব্য")}</th></tr>{rows}</table>
<table class="sum"><tr><td><b>{lab("Total", "মোট")}</b><br>{t['obtained']:g} / {t['max']:g}</td>
<td><b>{lab("Percentage", "শতকরা")}</b><br>{t['percent']:.2f}%</td>
<td><b>{lab("Grade", "গ্রেড")}</b><br>{e(t['grade'])} ({e(t['grade_desc'])})</td>
<td><b>{lab("Result", "ফলাফল")}</b><br>{result}</td></tr></table>
{feedback}
<div class="sig"><div>{lab("Evaluator's Signature", "মূল্যায়নকারীর স্বাক্ষর")}</div><div>{lab("Head of Department", "বিভাগীয় প্রধান")}</div></div>
<div class="foot">This is a computer-generated report card issued after faculty evaluation was finalised.<br>
এটি শিক্ষকের মূল্যায়ন চূড়ান্ত হওয়ার পর কম্পিউটার-উৎপন্ন রিপোর্ট কার্ড।</div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/katex.min.js"></script>
<script>
 if (typeof katex !== "undefined") {{
   document.querySelectorAll(".tex").forEach(function (el) {{
     try {{ katex.render(el.getAttribute("data-tex"), el, {{displayMode: el.classList.contains("disp"), throwOnError: false}}); }} catch (err) {{}}
   }});
 }}
</script>
</body></html>"""


# ======================================================================
# THEME — Visual theme: neon CSS, floating 3D cubes and the Three.js hero banner.
# ======================================================================
NEON_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Orbitron:wght@600;800&family=Poppins:wght@300;400;600&family=Noto+Sans+Bengali:wght@400;600;700&display=swap');

:root{
  --c1:#ff2e97; --c2:#7b2ff7; --c3:#00e5ff; --c4:#ffd400; --c5:#00ff9d;
}

/* ---------- Animated gradient backdrop ---------- */
.stApp{
  background: linear-gradient(135deg,#0b0420,#1a0638,#05172e,#2a0845,#031c2e);
  background-size: 400% 400%;
  animation: bgShift 22s ease infinite;
  font-family:'Poppins','Noto Sans Bengali',sans-serif;
}
@keyframes bgShift{0%{background-position:0% 50%}50%{background-position:100% 50%}100%{background-position:0% 50%}}
[data-testid="stHeader"]{background:transparent;}
.block-container{position:relative;z-index:2;padding-top:1.5rem;}

/* ---------- Floating 3D cubes in background ---------- */
.scene3d{position:fixed;inset:0;perspective:900px;z-index:0;pointer-events:none;overflow:hidden;}
[data-testid="stFileUploader"] [data-testid="stFileChip"] button,[data-testid="stFileUploader"] [data-testid="stFileUploaderFile"] button,
[data-testid="stFileUploaderDeleteBtn"] button{background:rgba(255,46,151,.45) !important;box-shadow:none !important;
  border-radius:50% !important;min-width:26px;min-height:26px;padding:0 !important;}
[data-testid="stFileUploader"] [data-testid="stFileChip"] button *,[data-testid="stFileUploaderDeleteBtn"] button *{color:#fff !important;}
[data-testid="stFileUploader"] [data-testid="stFileChip"] button svg,[data-testid="stFileUploader"] [data-testid="stFileChip"] button svg *,
[data-testid="stFileUploaderDeleteBtn"] button svg,[data-testid="stFileUploaderDeleteBtn"] button svg *{fill:none !important;stroke:#fff !important;stroke-width:2.2;}
.cube{position:absolute;width:60px;height:60px;transform-style:preserve-3d;
      animation:spin 14s linear infinite, floaty 9s ease-in-out infinite;}
.cube div{position:absolute;width:60px;height:60px;border:2px solid;opacity:.55;
          box-shadow:0 0 18px currentColor, inset 0 0 18px currentColor;}
.cube div:nth-child(1){transform:translateZ(30px)}
.cube div:nth-child(2){transform:rotateY(90deg) translateZ(30px)}
.cube div:nth-child(3){transform:rotateY(180deg) translateZ(30px)}
.cube div:nth-child(4){transform:rotateY(-90deg) translateZ(30px)}
.cube div:nth-child(5){transform:rotateX(90deg) translateZ(30px)}
.cube div:nth-child(6){transform:rotateX(-90deg) translateZ(30px)}
.cube.a{left:6%;top:18%;color:var(--c1);animation-duration:12s,8s}
.cube.b{left:88%;top:12%;color:var(--c3);animation-duration:17s,10s;transform:scale(1.5)}
.cube.c{left:80%;top:68%;color:var(--c4);animation-duration:15s,7s}
.cube.d{left:10%;top:72%;color:var(--c5);animation-duration:20s,11s;transform:scale(1.8)}
.cube.e{left:50%;top:88%;color:var(--c2);animation-duration:13s,9s}
.cube div{border-color:currentColor;}
@keyframes spin{from{transform:rotateX(0) rotateY(0) rotateZ(0)}to{transform:rotateX(360deg) rotateY(720deg) rotateZ(360deg)}}
@keyframes floaty{0%,100%{margin-top:0}50%{margin-top:-50px}}

/* ---------- Typography ---------- */
h1,h2,h3,h4,h5{font-family:'Orbitron','Noto Sans Bengali',sans-serif !important;letter-spacing:.5px;}
h1{
  background:linear-gradient(90deg,var(--c1),var(--c4),var(--c3),var(--c1));
  background-size:300% auto;-webkit-background-clip:text;background-clip:text;
  -webkit-text-fill-color:transparent;animation:shine 6s linear infinite;
  text-shadow:0 0 30px rgba(255,46,151,.35);
}
@keyframes shine{to{background-position:300% center}}
h2,h3{color:var(--c3) !important;text-shadow:0 0 14px rgba(0,229,255,.55);}
h4{color:#ffb3e1 !important;text-shadow:0 0 10px rgba(255,46,151,.5);}
p,li,label,span,.stMarkdown,[data-testid="stWidgetLabel"] p,[data-testid="stCaptionContainer"]{color:#e9e4ff;}
hr{border:none !important;height:2px !important;
   background:linear-gradient(90deg,transparent,var(--c1),var(--c3),var(--c4),transparent) !important;
   box-shadow:0 0 12px var(--c1);}

/* ---------- Tabs ---------- */
.stTabs [data-baseweb="tab-list"]{gap:10px;background:rgba(255,255,255,.04);padding:8px;border-radius:16px;
  border:1px solid rgba(255,255,255,.12);backdrop-filter:blur(10px);}
.stTabs [data-baseweb="tab"]{border-radius:12px;padding:10px 18px;color:#cfc4ff;
  transition:all .3s;transform-style:preserve-3d;}
.stTabs [data-baseweb="tab"]:hover{transform:translateY(-4px) rotateX(12deg);color:#fff;
  background:rgba(123,47,247,.35);box-shadow:0 8px 20px rgba(123,47,247,.5);}
.stTabs [aria-selected="true"]{background:linear-gradient(135deg,var(--c1),var(--c2)) !important;
  color:#fff !important;box-shadow:0 0 22px rgba(255,46,151,.7);}
.stTabs [data-baseweb="tab-highlight"],.stTabs [data-baseweb="tab-border"]{display:none;}

/* ---------- Inputs (glass) ---------- */
[data-baseweb="input"],[data-baseweb="base-input"],[data-baseweb="textarea"],
.stTextInput>div>div,.stTextArea>div>div,.stNumberInput>div>div{
  background:#1b0a3d !important;border-radius:12px !important;}
.stTextInput input,.stTextArea textarea,.stNumberInput input,
[data-baseweb="input"] input,[data-baseweb="textarea"] textarea,[data-baseweb="base-input"] input,
[data-baseweb="select"] *{
  background:#1b0a3d !important;color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;
  caret-color:#00e5ff !important;}
.stTextInput input::placeholder,.stTextArea textarea::placeholder,.stNumberInput input::placeholder{
  color:#9d8fd1 !important;-webkit-text-fill-color:#9d8fd1 !important;opacity:1 !important;}
.stNumberInput button{background:#2a1260 !important;color:#fff !important;}
.stTextInput input,.stTextArea textarea,.stNumberInput input,[data-baseweb="select"]>div{
  background:#1b0a3d !important;color:#fff !important;
  border:1px solid rgba(0,229,255,.35) !important;border-radius:12px !important;
  backdrop-filter:blur(8px);transition:all .3s;}
.stTextInput input:focus,.stTextArea textarea:focus,.stNumberInput input:focus{
  border-color:var(--c1) !important;box-shadow:0 0 0 2px rgba(255,46,151,.45),0 0 25px rgba(255,46,151,.45) !important;
  transform:translateY(-2px);}
[data-baseweb="popover"] ul{background:#1a0638 !important;}
[data-baseweb="popover"] li{color:#fff !important;}
[data-testid="stFileUploader"] section{background:rgba(255,255,255,.05);border:2px dashed var(--c3);
  border-radius:16px;transition:all .3s;}
[data-testid="stFileUploader"] section:hover{border-color:var(--c1);box-shadow:0 0 25px rgba(255,46,151,.5);
  transform:perspective(600px) rotateX(3deg) scale(1.01);}
[data-testid="stFileUploader"] section *{color:#e9e4ff !important;}
[data-testid="stFileUploader"] button,
[data-testid="stFileUploaderDropzone"] button{
  background:linear-gradient(135deg,#ff2e97,#7b2ff7) !important;
  border:none !important;border-radius:12px !important;
  box-shadow:0 5px 0 #4a1a8f,0 8px 20px rgba(123,47,247,.5) !important;transition:all .25s;}
[data-testid="stFileUploader"] button *,
[data-testid="stFileUploaderDropzone"] button *{color:#ffffff !important;fill:#ffffff !important;
  -webkit-text-fill-color:#ffffff !important;font-weight:600;}
[data-testid="stFileUploader"] button:hover,
[data-testid="stFileUploaderDropzone"] button:hover{
  transform:translateY(-3px);box-shadow:0 8px 0 #4a1a8f,0 14px 26px rgba(255,46,151,.6) !important;}
[data-testid="stFileUploaderFile"],[data-testid="stFileChip"]{
  background:rgba(27,10,61,.9) !important;border-radius:12px;border:1px solid rgba(0,229,255,.4);}
[data-testid="stFileUploaderFile"] *,[data-testid="stFileChip"] *{color:#ffffff !important;}
[data-testid="stFileUploaderDeleteBtn"] button{background:transparent !important;box-shadow:none !important;}

/* ---------- Radio options as 3D cards ---------- */
.stRadio [role="radiogroup"] label{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.15);
  border-radius:14px;padding:10px 16px;margin-bottom:8px;transition:all .25s;transform-style:preserve-3d;}
.stRadio [role="radiogroup"] label:hover{transform:perspective(600px) translateZ(14px) rotateY(-4deg) translateX(6px);
  background:linear-gradient(90deg,rgba(255,46,151,.3),rgba(0,229,255,.25));
  box-shadow:0 10px 25px rgba(0,229,255,.35);border-color:var(--c3);}

/* ---------- Buttons ---------- */
.stButton>button,.stFormSubmitButton>button,.stDownloadButton>button{
  background:linear-gradient(135deg,var(--c1),var(--c2),var(--c3));background-size:250% 250%;
  color:#fff !important;font-weight:600;border:none;border-radius:14px;padding:.7rem 1rem;
  box-shadow:0 8px 0 #4a1a8f,0 14px 30px rgba(123,47,247,.55);
  transition:all .25s;animation:btnflow 5s ease infinite;}
@keyframes btnflow{0%{background-position:0% 50%}50%{background-position:100% 50%}100%{background-position:0% 50%}}
.stButton>button:hover,.stFormSubmitButton>button:hover,.stDownloadButton>button:hover{
  transform:translateY(-4px) scale(1.02);box-shadow:0 12px 0 #4a1a8f,0 22px 40px rgba(255,46,151,.6);color:#fff !important;}
.stButton>button:active,.stFormSubmitButton>button:active{transform:translateY(6px);box-shadow:0 2px 0 #4a1a8f,0 4px 12px rgba(0,0,0,.5);}
.stButton>button[kind="primary"]{background:linear-gradient(135deg,var(--c4),var(--c1),var(--c2));
  box-shadow:0 8px 0 #8a1450,0 14px 34px rgba(255,46,151,.65);animation:btnflow 4s ease infinite, pulse 2.2s infinite;}
@keyframes pulse{0%,100%{filter:brightness(1)}50%{filter:brightness(1.25)}}

/* ---------- Metrics as tilted 3D cards ---------- */
[data-testid="stMetric"]{background:linear-gradient(145deg,rgba(123,47,247,.35),rgba(0,229,255,.18));
  border:1px solid rgba(255,255,255,.25);border-radius:18px;padding:16px 18px;
  transform:perspective(800px) rotateX(6deg) rotateY(-6deg);transition:all .4s;
  box-shadow:0 18px 35px rgba(0,0,0,.5),0 0 25px rgba(123,47,247,.45);}
[data-testid="stMetric"]:hover{transform:perspective(800px) rotateX(0) rotateY(0) translateY(-8px) scale(1.04);
  box-shadow:0 26px 45px rgba(0,0,0,.55),0 0 40px rgba(0,229,255,.7);}
[data-testid="stMetricValue"]{color:var(--c4) !important;text-shadow:0 0 14px rgba(255,212,0,.7);
  font-family:'Orbitron',sans-serif;}
[data-testid="stMetricLabel"] *{color:#bfe9ff !important;}

/* ---------- Alerts ---------- */
[data-testid="stAlert"]{border-radius:16px;backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.2);
  animation:slideIn .6s ease both;}
@keyframes slideIn{from{opacity:0;transform:translateX(-40px) rotateY(25deg)}to{opacity:1;transform:none}}
[data-testid="stAlert"] *{color:#fff !important;}
[data-testid="stAlert"],[data-testid="stAlert"]>div,[data-testid="stAlert"] [data-baseweb="notification"]{
  background:rgba(27,10,61,.92) !important;border:1px solid rgba(0,229,255,.55) !important;
  border-left:6px solid #00e5ff !important;box-shadow:0 0 20px rgba(0,229,255,.3);}
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]),
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"])>div{
  background:rgba(0,70,45,.9) !important;border-color:#00ff9d !important;box-shadow:0 0 20px rgba(0,255,157,.35);}
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]),
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"])>div{
  background:rgba(90,65,0,.9) !important;border-color:#ffd400 !important;box-shadow:0 0 20px rgba(255,212,0,.35);}
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]),
[data-testid="stAlert"]:has([data-testid="stAlertContentError"])>div{
  background:rgba(95,10,45,.92) !important;border-color:#ff2e97 !important;box-shadow:0 0 20px rgba(255,46,151,.4);}
[data-testid="stAlert"] ::selection{background:#ff2e97;color:#fff;}

/* ---------- Forms & expanders ---------- */
[data-testid="stForm"]{background:rgba(255,255,255,.04);border:1px solid rgba(255,46,151,.4);
  border-radius:20px;box-shadow:0 0 30px rgba(255,46,151,.25);}
</style>

<div class="scene3d">
  <div class="cube a"><div></div><div></div><div></div><div></div><div></div><div></div></div>
  <div class="cube b"><div></div><div></div><div></div><div></div><div></div><div></div></div>
  <div class="cube c"><div></div><div></div><div></div><div></div><div></div><div></div></div>
  <div class="cube d"><div></div><div></div><div></div><div></div><div></div><div></div></div>
  <div class="cube e"><div></div><div></div><div></div><div></div><div></div><div></div></div>
</div>
"""

EXTRA_CSS = """
<style>
/* ---------- v2 additions: sidebar, expanders, tables, code, progress ---------- */
[data-testid="stSidebar"]{background:linear-gradient(180deg,#14072e,#0a1030 60%,#1a0638);
  border-right:1px solid rgba(0,229,255,.35);box-shadow:0 0 30px rgba(123,47,247,.4);}
[data-testid="stSidebar"] *{color:#e9e4ff;}
[data-testid="stSidebar"] .stRadio [role="radiogroup"] label{padding:8px 12px;margin-bottom:6px;}
[data-testid="stSidebar"] .stRadio [role="radiogroup"] label:hover{transform:perspective(600px) translateZ(8px) translateX(5px);}
[data-testid="stExpander"]{background:rgba(255,255,255,.05);border:1px solid rgba(0,229,255,.3) !important;
  border-radius:16px;overflow:hidden;}
[data-testid="stExpander"] summary,[data-testid="stExpander"] summary *{color:#fff !important;}
pre,code{background:#120628 !important;color:#7dffcf !important;border-radius:10px;}
[data-testid="stCode"] pre{border:1px solid rgba(0,255,157,.35);}
[data-testid="stProgress"]>div>div{background:rgba(255,255,255,.12) !important;}
[data-testid="stProgress"] div[role="progressbar"]>div{background:linear-gradient(90deg,#ff2e97,#ffd400,#00ff9d) !important;}
[data-testid="stDataFrame"]{border:1px solid rgba(0,229,255,.4);border-radius:14px;overflow:hidden;
  box-shadow:0 0 22px rgba(0,229,255,.25);}
[data-testid="stCheckbox"] label span{color:#e9e4ff !important;}
.stSelectbox [data-baseweb="select"] *{color:#fff !important;}
[data-testid="stVerticalBlockBorderWrapper"]{border-color:rgba(0,229,255,.35) !important;border-radius:16px;}
.pin-card{margin:14px 0;padding:22px;border-radius:20px;text-align:center;
  background:linear-gradient(135deg,rgba(255,212,0,.25),rgba(255,46,151,.3),rgba(123,47,247,.35));
  border:2px solid #ffd400;box-shadow:0 0 40px rgba(255,212,0,.5);
  transform:perspective(900px) rotateX(5deg);}
.pin-card .pin{font-family:Orbitron,sans-serif;font-size:2.6rem;letter-spacing:12px;color:#fff;
  text-shadow:0 0 22px #ffd400;}
.dept-card{padding:26px;border-radius:22px;margin:10px 0 18px;
  background:linear-gradient(135deg,rgba(255,46,151,.28),rgba(123,47,247,.32),rgba(0,229,255,.25));
  border:1px solid rgba(255,255,255,.3);box-shadow:0 18px 45px rgba(123,47,247,.5);
  transform:perspective(1000px) rotateX(3deg);}
.role-chip{display:inline-block;padding:3px 12px;border-radius:999px;font-size:.8rem;font-weight:600;
  background:linear-gradient(90deg,#00ff9d,#00e5ff);color:#06122a !important;}
.role-chip.student{background:linear-gradient(90deg,#ffd400,#ff2e97);}

/* ---------- v3 fixes: metric numbers, expander headers, charts, Bengali font ---------- */
[data-testid="stMetricValue"],[data-testid="stMetricValue"] *{font-size:1.6rem !important;white-space:normal !important;
  overflow:visible !important;text-overflow:clip !important;line-height:1.2 !important;}
[data-testid="stMetric"]{overflow:visible !important;}
[data-testid="stExpander"] summary,[data-testid="stExpander"] details>summary{background:rgba(27,10,61,.95) !important;border-radius:14px;}
[data-testid="stExpander"] details{background:transparent !important;}
[data-testid="stVegaLiteChart"],[data-testid="stArrowVegaLiteChart"]{background:#ffffff;border-radius:14px;padding:10px;
  box-shadow:0 0 25px rgba(0,229,255,.28);overflow:hidden;}

.site-footer{margin:46px 0 8px;padding:14px 10px;text-align:center;font-size:.82rem;line-height:1.7;color:#cfc4ff;
  border-top:1px solid rgba(0,229,255,.35);background:linear-gradient(90deg,transparent,rgba(123,47,247,.18),transparent);}
.rev-card{padding:12px 16px;border-radius:14px;margin:8px 0;background:rgba(255,255,255,.06);border:1px solid rgba(0,229,255,.25);}
.rev-card .who{font-weight:600;color:#fff;} .rev-card .meta{color:#b9aee8;font-size:.78rem;}

/* ---------- dark inputs, dropdown menus and placeholders (readable text everywhere) ---------- */
[data-baseweb="select"] div,
[data-baseweb="base-input"] input,
.stTextInput input,
.stNumberInput input,
.stTextArea textarea{background-color:#121629 !important;color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
[data-baseweb="popover"],[data-baseweb="menu"],ul[role="listbox"]{background-color:#121629 !important;color:#ffffff !important;}
[data-baseweb="menu"] li,div[role="option"]{background-color:#121629 !important;color:#ffffff !important;}
[data-baseweb="menu"] li:hover,div[role="option"]:hover,div[role="option"] [aria-selected="true"]{
  background-color:#2b335c !important;color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
input::placeholder,textarea::placeholder{color:#94a3b8 !important;-webkit-text-fill-color:#94a3b8 !important;}

/* ================= CONTRAST RULE (last, so it wins): every box = dark background + white text ================= */
.stApp input:not([type="checkbox"]):not([type="radio"]):not([type="file"]):not([type="range"]):not([type="color"]),
.stApp textarea,.stApp [contenteditable="true"]{
  background-color:#121629 !important;color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;caret-color:#00e5ff !important;}
.stApp input::placeholder,.stApp textarea::placeholder{color:#94a3b8 !important;-webkit-text-fill-color:#94a3b8 !important;opacity:1 !important;}
.stApp input:-webkit-autofill,.stApp input:-webkit-autofill:focus{
  -webkit-text-fill-color:#ffffff !important;-webkit-box-shadow:0 0 0 1000px #121629 inset !important;caret-color:#ffffff;}
.stApp [data-baseweb="input"],.stApp [data-baseweb="base-input"],.stApp [data-baseweb="textarea"],
.stApp [data-baseweb="select"]>div{background-color:#121629 !important;}
.stApp [data-baseweb="select"] *,.stApp [role="combobox"],.stApp [role="combobox"] *{color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
.stApp [data-baseweb="select"] div{background-color:#121629 !important;}
.stApp [data-baseweb="select"] [data-baseweb="tag"],.stApp [data-baseweb="select"] [data-baseweb="tag"] div{background-color:#7b2ff7 !important;}
.stApp [data-baseweb="select"] svg{fill:#ffffff !important;}
[data-baseweb="popover"] [data-baseweb="menu"],[data-baseweb="popover"] ul,[role="listbox"]{background-color:#121629 !important;}
[data-baseweb="menu"] li,[data-baseweb="menu"] li *,[role="option"],[role="option"] *{color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
[data-baseweb="menu"] li:hover,[role="option"]:hover,[role="option"][aria-selected="true"]{background-color:#2b335c !important;}
[data-baseweb="calendar"]{background-color:#121629 !important;}
[data-baseweb="calendar"] *{color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
[data-baseweb="calendar"] [aria-selected="true"],[data-baseweb="calendar"] [aria-selected="true"] *{background-color:#7b2ff7 !important;}

/* ---- newer Streamlit (react-aria widgets): same dark-box / white-text rule ---- */
.stApp :is([data-testid="stSelectbox"],[data-testid="stMultiSelect"],[data-testid="stTextInput"],[data-testid="stTextArea"],
  [data-testid="stNumberInput"],[data-testid="stDateInput"],[data-testid="stTimeInput"]) :is([role="group"],.react-aria-ComboBox,.react-aria-Group){
  background-color:#121629 !important;}
.stApp :is([data-testid="stSelectbox"],[data-testid="stMultiSelect"],[data-testid="stDateInput"],[data-testid="stTimeInput"]) button{
  background-color:#121629 !important;color:#ffffff !important;box-shadow:none !important;}
.stApp :is([data-testid="stSelectbox"],[data-testid="stMultiSelect"],[data-testid="stDateInput"],[data-testid="stTimeInput"]) :is(input,span,div,svg){
  color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
.stApp :is([data-testid="stSelectbox"],[data-testid="stMultiSelect"]) svg{fill:#ffffff !important;}
.stApp :is([data-testid="stNumberInput"]) button{background-color:#2a1260 !important;color:#ffffff !important;}
[data-rac][role="dialog"],.react-aria-Popover,.react-aria-ListBox,[role="grid"]{background-color:#121629 !important;color:#ffffff !important;}
.react-aria-Popover *,[role="grid"] *,[data-rac][role="dialog"] *{color:#ffffff !important;-webkit-text-fill-color:#ffffff !important;}
[role="gridcell"] [data-selected="true"],[role="gridcell"][aria-selected="true"],[role="gridcell"] [aria-selected="true"]{background-color:#7b2ff7 !important;}

.stApp [data-testid="stDateInput"]>div,.stApp [data-testid="stDateInput"]>div div,.stApp [data-testid="stDateInput"]>div button,
.stApp [data-testid="stTimeInput"]>div,.stApp [data-testid="stTimeInput"]>div div{background-color:#121629 !important;}
.stApp [data-testid="stMultiSelect"] [data-tag] button{background-color:transparent !important;}

/* Study Materials: make the full-PDF link match the dark screenshot-download panel. */
.stApp [data-testid="stLinkButton"] a{
  background:rgba(27,10,61,.95) !important;
  color:#ffffff !important;
  -webkit-text-fill-color:#ffffff !important;
  border:1px solid rgba(0,229,255,.55) !important;
  border-radius:12px !important;
  box-shadow:0 0 16px rgba(0,229,255,.18) !important;
}
.stApp [data-testid="stLinkButton"] a:hover{
  background:linear-gradient(135deg,#24104f,#142448) !important;
  border-color:#00e5ff !important;
  color:#ffffff !important;
}
</style>
"""

THREE_HERO = """
<div id="wrap" style="width:100%;height:100%;position:relative;font-family:sans-serif;">
  <canvas id="c" style="width:100%;height:100%;display:block;"></canvas>
  <div style="position:absolute;left:0;right:0;bottom:8px;text-align:center;color:#fff;
       font-size:13px;letter-spacing:4px;text-shadow:0 0 12px #00e5ff;">
       MOVE YOUR MOUSE · EXPLORE THE BRIDGE
  </div>
</div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
<script>
const canvas=document.getElementById('c');
const renderer=new THREE.WebGLRenderer({canvas,alpha:true,antialias:true});
renderer.setPixelRatio(Math.min(window.devicePixelRatio,2));
const scene=new THREE.Scene();
const camera=new THREE.PerspectiveCamera(55,2,0.1,100);camera.position.z=7;

const knot=new THREE.Mesh(new THREE.TorusKnotGeometry(1.3,0.4,180,24),
  new THREE.MeshStandardMaterial({color:0xff2e97,metalness:.7,roughness:.2,emissive:0x330022}));
scene.add(knot);
const wire=new THREE.Mesh(new THREE.IcosahedronGeometry(2.6,1),
  new THREE.MeshBasicMaterial({color:0x00e5ff,wireframe:true,transparent:true,opacity:.35}));
scene.add(wire);
const ring=new THREE.Mesh(new THREE.TorusGeometry(3.4,0.03,16,120),
  new THREE.MeshBasicMaterial({color:0xffd400}));
ring.rotation.x=Math.PI/2.4;scene.add(ring);
const ring2=ring.clone();ring2.material=new THREE.MeshBasicMaterial({color:0x7b2ff7});
ring2.rotation.x=-Math.PI/3;ring2.rotation.y=.6;scene.add(ring2);

const orbs=[];const cols=[0x00ff9d,0xffd400,0x00e5ff,0xff2e97,0x7b2ff7];
cols.forEach((c,i)=>{
  const m=new THREE.Mesh(new THREE.SphereGeometry(.22,24,24),
    new THREE.MeshStandardMaterial({color:c,emissive:c,emissiveIntensity:.6}));
  m.userData={r:3+i*.25,s:.6+i*.15,o:i*1.3};scene.add(m);orbs.push(m);
});

const N=900,pos=new Float32Array(N*3),col=new Float32Array(N*3);
for(let i=0;i<N;i++){
  pos[i*3]=(Math.random()-.5)*26;pos[i*3+1]=(Math.random()-.5)*14;pos[i*3+2]=(Math.random()-.5)*14;
  const k=new THREE.Color().setHSL(Math.random(),1,.6);col.set([k.r,k.g,k.b],i*3);
}
const g=new THREE.BufferGeometry();
g.setAttribute('position',new THREE.BufferAttribute(pos,3));
g.setAttribute('color',new THREE.BufferAttribute(col,3));
const pts=new THREE.Points(g,new THREE.PointsMaterial({size:.07,vertexColors:true}));
scene.add(pts);

scene.add(new THREE.AmbientLight(0xffffff,.5));
const l1=new THREE.PointLight(0x00e5ff,2,30);l1.position.set(5,4,5);scene.add(l1);
const l2=new THREE.PointLight(0xff2e97,2,30);l2.position.set(-5,-3,4);scene.add(l2);

let mx=0,my=0;
window.addEventListener('mousemove',e=>{mx=(e.clientX/innerWidth-.5)*2;my=(e.clientY/innerHeight-.5)*2;});
function resize(){const w=canvas.clientWidth,h=canvas.clientHeight;renderer.setSize(w,h,false);
  camera.aspect=w/h;camera.updateProjectionMatrix();}
window.addEventListener('resize',resize);resize();

const clock=new THREE.Clock();
(function loop(){
  const t=clock.getElapsedTime();
  knot.rotation.x=t*.5+my*.6;knot.rotation.y=t*.7+mx*.8;
  const s=1+Math.sin(t*2)*.05;knot.scale.set(s,s,s);
  wire.rotation.y=-t*.25;wire.rotation.x=t*.15;
  ring.rotation.z=t*.6;ring2.rotation.z=-t*.4;
  orbs.forEach(o=>{const d=o.userData;o.position.set(Math.cos(t*d.s+d.o)*d.r,Math.sin(t*d.s*1.3+d.o)*1.6,Math.sin(t*d.s+d.o)*d.r);});
  pts.rotation.y=t*.03;
  camera.position.x+=(mx*1.5-camera.position.x)*.05;
  camera.position.y+=(-my*1-camera.position.y)*.05;camera.lookAt(0,0,0);
  l1.color.setHSL((t*.05)%1,1,.6);
  renderer.render(scene,camera);requestAnimationFrame(loop);
})();
</script>
"""


# ======================================================================
# VIEWS/HOME — Landing page: department selection.
# ======================================================================
def _enter():
    choice = st.session_state.get(f"dept_choice_{lang()}")
    if choice != st.session_state.get("dept"):
        for k in ("stu_step", "stu_draft", "stu_primed", "stu_result"):
            st.session_state.pop(k, None)
    st.session_state["dept"] = choice
    goto(P_TAKE)


def render_home():
    render_hero(320)
    st.title(tr("Academia"))
    st.markdown("<div style='font-size:1.05rem;font-weight:600;color:#d6f6ff;margin-top:-6px;margin-bottom:10px;'>" + tr("Departmental Repository, Assessment & Grading Portal") + "</div>", unsafe_allow_html=True)
    st.markdown(f"<div style='font-size:1.55rem;font-weight:700;color:#ffd400;line-height:1.15;margin-bottom:2px;'>{tr(INSTITUTION_NAME)}</div><div style='font-size:0.95rem;color:#cfc4ff;line-height:1.25;margin-top:0;'>{tr(INSTITUTION_ADDRESS)}</div>", unsafe_allow_html=True)
    st.markdown("<div style='font-size:0.85rem;color:#cfc4ff;margin-top:14px;'>" + tr("Use the menu on the left (☰ on phones) to switch language.") + "</div>", unsafe_allow_html=True)
    st.markdown("---")

    st.markdown(tr("<div class='dept-card'><h3 style='margin:0'>🏛️ Select Your Department</h3>"
                "<div style='margin-top:6px'>Pick the department whose assessments and resources you need.</div></div>"),
                unsafe_allow_html=True)
    current = st.session_state.get("dept")
    idx = DEPARTMENTS.index(current) if current in DEPARTMENTS else None
    st.selectbox(
        tr("Choose the academic department whose resources you want to access"),
        DEPARTMENTS, index=idx, placeholder=tr("Select a department…"), key=f"dept_choice_{lang()}", format_func=dname,
    )

    chosen = st.session_state.get(f"dept_choice_{lang()}")
    st.button(tr("🚀 Enter Student Portal"), type="primary", disabled=not chosen,
              on_click=_enter, **STRETCH)

    def _role_card(col, text):
        # Heading gets a fixed height and the text always starts at the same level, so the three
        # columns stay aligned even when an emoji (e.g. 🛡️) renders with a taller line box.
        head, body = tr(text).split("\n", 1)
        head = head.lstrip("# ").strip()
        col.markdown(
            "<h5 style='margin:0 0 .5rem 0;padding:0;height:2.6rem;line-height:2.6rem;overflow:visible;"
            "white-space:nowrap;'>" + head + "</h5>"
            "<p style='margin:0;padding:0;line-height:1.6;'>" + body.strip() + "</p>",
            unsafe_allow_html=True,
        )

    c1, c2, c3 = st.columns(3)
    _role_card(c1, "##### 🎓 Students\nTake assessments, review and edit answers, then download your report card.")
    _role_card(c2, "##### 👨‍🏫 Faculty\nSign in from the sidebar to create questions, evaluate and view analytics.")
    _role_card(c3, "##### 🛡️ Administrators\nManage departmental faculty credentials and monitor all departments.")
    signed_in = current_user()
    if signed_in is None:
        st.info(tr("🔐 Faculty and administrators: open **Faculty Login** from the sidebar. "
                "Teacher pages are never shown to students."))
    elif current and can_manage(signed_in, current):
        st.markdown("---")
        st.subheader(tr("👨‍🏫 Faculty Quick Access"))
        quick_links = [
            (P_CREATOR, "✍️ Question Creator"),
            (P_TESTS, "🧪 Tests"),
            (P_ROSTER, "👥 Students"),
            (P_UPLOAD, "📤 Upload Materials"),
            (P_EVAL, "👨‍🏫 Evaluation"),
            (P_ANALYTICS, "📊 Analytics"),
        ]
        quick_cols = st.columns(3)
        for i, (target, label) in enumerate(quick_links):
            with quick_cols[i % 3]:
                if st.button(tr(label), key=f"home_quick_{i}", use_container_width=True):
                    goto(target)
                    st.rerun()


# ======================================================================
# VIEWS/LOGIN — Faculty / administrator sign-in.
# ======================================================================
def render_login(dept):
    banner(tr("🔐 Faculty Sign-In"), tr("Department-scoped credentials issued by the administrator"))
    if dept:
        st.markdown(trf("Signing in to: **{0}**", dept))
    else:
        st.warning(tr("Select your department on the **Home** page first (administrators may sign in directly)."))
    with st.form("login_form", clear_on_submit=False):
        username = st.text_input(tr("Username"), autocomplete="username")
        password = st.text_input(tr("Password"), type="password", autocomplete="current-password")
        go = st.form_submit_button(tr("🔓 Sign In"), **STRETCH)
    if go:
        ok, msg = login(username, password, dept)
        if ok:
            user = st.session_state["auth"]
            if user["must_change"]:
                st.session_state["flash"] = "🔑 Please set a new password to continue."
                goto(P_ACCOUNT)
            else:
                goto(P_ADMIN if user["role"] == "admin" else P_CREATOR)
            st.rerun()
        else:
            st.error(tr(msg))
    st.caption(tr("After 5 failed attempts the account is locked for 5 minutes. Sessions expire after 30 idle minutes."))


# ======================================================================
# VIEWS/ACCOUNT — Password change + sign-out for the logged-in teacher/admin.
# ======================================================================
def render_account(user):
    banner(tr("⚙️ My Account"), trf("Signed in as **{0}** · role: {1}", user['username'], user['role']))
    if "pw_ok" in st.session_state:
        st.success(tr(st.session_state.pop("pw_ok")))
    if user.get("must_change"):
        st.warning(tr("You are using a temporary password. Set a new one to unlock the dashboards."))
    else:
        full_name_form(user.get("dept"), user["username"])
    with st.form("pw_form", clear_on_submit=True):
        old = st.text_input(tr("Current password"), type="password")
        new = st.text_input(trf("New password (min {0} chars, letters + digits)", MIN_PASSWORD_LEN), type="password")
        new2 = st.text_input(tr("Repeat new password"), type="password")
        go = st.form_submit_button(tr("🔑 Change Password"), **STRETCH)
    if go:
        if new != new2:
            st.error(tr("The new passwords do not match."))
        else:
            err = change_password(user, old, new)
            if err:
                st.error(tr(err))
            else:
                st.session_state["pw_ok"] = "✅ Password updated. Use the NEW password the next time you sign in."
                st.rerun()
    st.markdown("---")
    if st.button(tr("🚪 Sign Out"), **STRETCH):
        logout()
        goto(P_HOME)
        st.rerun()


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


# ======================================================================
# VIEWS/STUDENT — Student side: pick a test -> answer (timed) -> review/edit -> final submit; roster login; My Results.
# ======================================================================
MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024
SLOTS = {"doc": "w_up_{qid}", "code_file": "w_pyup_{qid}"}
_FLOW_KEYS = ("stu_step", "stu_draft", "stu_primed", "stu_result", "stu_test", "stu_started", "stu_seed")

_TIMER_HTML = """<div id="t" style="font-family:Orbitron,monospace,sans-serif;font-size:26px;color:#fff;text-align:center;
padding:8px;border-radius:14px;background:linear-gradient(120deg,rgba(255,46,151,.35),rgba(123,47,247,.35));
border:1px solid rgba(255,255,255,.3)">⏱️ <span id="s"></span></div>
<script>let r=__SEC__;const s=document.getElementById('s'),t=document.getElementById('t');
function f(){const h=Math.floor(r/3600),m=Math.floor(r%3600/60),x=r%60;
s.textContent=(h?String(h).padStart(2,'0')+':':'')+String(m).padStart(2,'0')+':'+String(x).padStart(2,'0');
if(r<=60)t.style.boxShadow='0 0 25px #ff2e97';if(r<=0){s.textContent='00:00';return}r--;setTimeout(f,1000)}f();</script>"""

if hasattr(st, "fragment"):
    @st.fragment(run_every=10)
    def _expiry_watch(deadline):
        """Every 10 s: when the time is up, rerun the whole app so the answers get auto-submitted."""
        if now() > deadline:
            st.rerun()
else:
    def _expiry_watch(deadline):
        return None


# ------------------------------------------------------------------ state helpers
def _init():
    ss.setdefault("stu_step", "pick")             # pick | answer | review | done
    ss.setdefault("stu_draft", {"name": "", "roll": "", "answers": {}})
    ss.setdefault("stu_primed", False)


def _reset():
    for k in list(ss.keys()):
        if k.startswith("w_") or k in _FLOW_KEYS:
            del ss[k]
    _init()


def _slots_for(q):
    return {"mcq": [], "short": ["doc"], "long": ["doc"], "code": ["code_file", "doc"]}[q["type"]]


def _prime(questions):
    """Copy the saved draft back into widget state when (re)entering the answer step."""
    if ss["stu_primed"]:
        return
    d = ss["stu_draft"]
    for q in questions:
        qid, a = q["id"], d["answers"].get(str(q["id"]), {})
        if q["type"] == "mcq":
            if a.get("choice") in q["options"]:
                ss[f"w_choice_{qid}"] = a["choice"]
            else:
                ss.pop(f"w_choice_{qid}", None)
        elif q["type"] == "code":
            ss[f"w_code_{qid}"] = a.get("code", "")
        else:
            ss[f"w_text_{qid}"] = a.get("text", "")
        for slot in SLOTS:
            ss[f"w_rm_{qid}_{slot}"] = False
    ss["stu_primed"] = True


def _collect(questions):
    """Read every widget into the draft. Returns a list of problems."""
    d, problems = ss["stu_draft"], []
    answers = {}
    for q in questions:
        qid = q["id"]
        prev = d["answers"].get(str(qid), {})
        a = {"choice": None, "text": "", "code": "", "files": {}}
        if q["type"] == "mcq":
            a["choice"] = ss.get(f"w_choice_{qid}")
        elif q["type"] == "code":
            a["code"] = ss.get(f"w_code_{qid}", "")
        else:
            a["text"] = ss.get(f"w_text_{qid}", "")
        for slot in _slots_for(q):
            up = ss.get(SLOTS[slot].format(qid=qid))
            if up is not None:
                if up.size > MAX_BYTES:
                    problems.append(f"Q{q['number']}: '{up.name}' is larger than {MAX_UPLOAD_MB} MB and was ignored.")
                else:
                    a["files"][slot] = {"name": up.name, "bytes": up.getvalue()}
            elif slot in prev.get("files", {}) and not ss.get(f"w_rm_{qid}_{slot}"):
                a["files"][slot] = prev["files"][slot]
        answers[str(qid)] = a
    d["answers"] = answers
    return problems


def _is_answered(q, a):
    if q["type"] == "mcq":
        return bool(a.get("choice"))
    return bool(a.get("text", "").strip() or a.get("code", "").strip() or a.get("files"))


def _identity(store):
    """(name, roll) of whoever is taking the test: the signed-in roster student, or what was typed."""
    s = current_student(store.dept)
    d = ss["stu_draft"]
    return (s["name"], s["roll"]) if s else (d["name"], d["roll"])


# ------------------------------------------------------------------ roster login
def _render_login(store):
    banner(tr("🎓 Student Login"), trf("Department of {0} — sign in with your roll number and PIN", store.dept))
    st.info(tr("Your class teacher gives you a roll number and a 6-digit PIN. Ask them if you have forgotten the PIN."))
    with st.form("student_login"):
        roll = st.text_input(tr("Roll Number"))
        pin = st.text_input(tr("PIN"), type="password", max_chars=6)
        go = st.form_submit_button(tr("🔓 Login"), **STRETCH)
    if go:
        ok, msg = student_login(store.dept, roll, pin)
        if ok:
            st.rerun()
        else:
            st.error(tr(msg))


# ------------------------------------------------------------------ tests available to students
def _available_tests(store, questions):
    tests = sorted([t for t in store.tests() if t.get("published")], key=lambda t: t.get("open_at") or t["created_at"])
    if not tests and questions:    # departments that have not created tests yet: one general test with all questions
        tests = [{"id": "ALL", "title": "General Assessment", "instructions": "", "question_ids": [q["id"] for q in questions],
                  "open_at": "", "close_at": "", "duration_min": 0, "shuffle_questions": False,
                  "shuffle_options": False, "published": True, "created_at": ""}]
    return tests


def _window_text(t):
    o, c = t.get("open_at"), t.get("close_at")
    parts = []
    if o:
        parts.append(trf("Opens: {0}", o[:16]))
    if c:
        parts.append(trf("Closes: {0}", c[:16]))
    return " · ".join(parts)


def _render_pick(store):
    banner(tr("📝 Take Assessment"), trf("Department of {0} — choose a test to begin", store.dept))
    questions = store.questions()
    tests = _available_tests(store, questions)
    if not tests:
        st.warning(tr("No tests have been published for this department yet. Please check back later."))
        return
    student = current_student(store.dept)
    if student:
        name, roll = student["name"], student["roll"]
        st.success(trf("Signed in as **{0}** (Roll {1})", name, roll))
    else:
        c1, c2 = st.columns(2)
        name = c1.text_input(tr("Student Name"), placeholder=tr("e.g. Rahul Sharma"), key="anon_name").strip()
        roll = c2.text_input(tr("Roll Number"), placeholder=tr("e.g. 102"), key="anon_roll").strip()
    submitted = {(s.get("test_id"), norm_roll(s["roll_no"])) for s in store.submissions()}
    at = now()
    by_id = {q["id"]: q for q in questions}
    for t in tests:
        status = test_status(t, at)
        total = sum(by_id[i]["max_marks"] for i in t["question_ids"] if i in by_id)
        icon = {"open": "🟢", "scheduled": "🕒", "closed": "🔒"}[status]
        with st.expander(f"{icon} {tr(t['title'])}", expanded=True):
            if t.get("instructions"):
                st.info(t["instructions"])
            meta = [trf("{0} question(s)", len(t["question_ids"])), trf("Total marks: {0:g}", total)]
            if t.get("duration_min"):
                meta.append(trf("Time limit: {0} min", t["duration_min"]))
            st.caption(" · ".join(meta))
            if _window_text(t):
                st.caption("🗓️ " + _window_text(t))
            already = bool(roll) and (t["id"], norm_roll(roll)) in submitted
            resume = bool(student and store.get_attempt(t["id"], student["roll"]))
            if already:
                st.success(tr("✅ You have already submitted this test."))
            elif status == "scheduled":
                st.info(tr("🕒 This test has not opened yet."))
            elif status == "closed":
                st.warning(tr("🔒 This test is closed."))
            elif st.button(tr("▶️ Resume test") if resume else tr("▶️ Start test"), key=f"start_{t['id']}", type="primary", **STRETCH):
                if not name or not roll:
                    st.error(tr("Please enter both your name and roll number."))
                else:
                    _start(store, t, student, name, roll)


def _start(store, t, student, name, roll):
    if student:
        started = parse_dt(store.start_attempt(t["id"], student["roll"])["started_at"])
        seed = f"{t['id']}-{student['key']}"
    else:
        started = now()
        seed = f"{t['id']}-{secrets.token_hex(4)}"
    deadline = attempt_deadline(t, started)
    if deadline and now() > deadline + timedelta(seconds=LATE_GRACE_SECONDS):
        st.error(tr("⏰ Your time for this test is over."))
        return
    _reset()
    ss.update(stu_test=t["id"], stu_started=started.strftime("%Y-%m-%d %H:%M:%S"), stu_seed=seed, stu_step="answer",
              stu_primed=False, stu_draft={"name": name, "roll": roll, "answers": {}})
    st.rerun()


def _test_context(store):
    """(test, questions in the order this student sees them, deadline) for the running attempt."""
    questions = store.questions()
    t = next((x for x in _available_tests(store, questions) if x["id"] == ss.get("stu_test")), None)
    if t is None:
        _reset()
        st.rerun()
    ids = set(t["question_ids"])
    qs = [dict(q) for q in questions if q["id"] in ids]
    seed = ss["stu_seed"]
    if t.get("shuffle_questions"):
        random.Random(seed).shuffle(qs)
    if t.get("shuffle_options"):
        for q in qs:
            if q["type"] == "mcq":
                opts = list(q["options"])
                random.Random(f"{seed}-{q['id']}").shuffle(opts)
                q["options"] = opts
    deadline = attempt_deadline(t, parse_dt(ss["stu_started"]))
    return t, qs, deadline


def _timer(deadline):
    if not deadline:
        return
    remaining = max(0, int((deadline - now()).total_seconds()))
    render_html(_TIMER_HTML.replace("__SEC__", str(remaining)), height=64)
    _expiry_watch(deadline)


# ------------------------------------------------------------------ step 1: answer
def _question_header(q):
    st.markdown(f"#### Q{html_escape(str(q['number']))}.")
    st.markdown(q["question"])
    tag = f" · _{q['identifier']}_" if q.get("identifier") else ""
    st.caption(trf("{0:.1f} mark(s) · {1}{2}", q['max_marks'], QUESTION_TYPES.get(q['type'], q['type']), tag))


def _file_slot(q, slot, label, types):
    qid = q["id"]
    existing = ss["stu_draft"]["answers"].get(str(qid), {}).get("files", {}).get(slot)
    if existing:
        c1, c2 = st.columns([3, 1])
        c1.caption(trf("📎 Attached: **{0}** ({1:.1f} KB) — upload below to replace", existing['name'], len(existing['bytes']) / 1024))
        c2.checkbox(tr("Remove"), key=f"w_rm_{qid}_{slot}")
    st.file_uploader(tr(label), type=types, key=SLOTS[slot].format(qid=qid))


def _render_answer(store, t, questions, deadline):
    _prime(questions)
    banner(tr(t["title"]), trf("Department of {0} — answer, review, modify, then submit", store.dept))
    _timer(deadline)
    name, roll = _identity(store)
    st.caption(trf("**Name:** {0}  ·  **Roll No.:** {1}", name, roll))
    st.info(tr("💡 Nothing is final yet. After answering you will get a **review screen** where you can still "
            "edit answers and replace uploaded files before the final submission."))
    st.markdown("---")

    for q in questions:
        qid = q["id"]
        _question_header(q)
        if q["type"] == "mcq":
            st.radio(tr("Choose"), q["options"], index=None, key=f"w_choice_{qid}", label_visibility="collapsed")
        elif q["type"] == "short":
            st.text_input(tr("Answer"), placeholder=tr("Type a concise answer…"), key=f"w_text_{qid}", label_visibility="collapsed")
            _file_slot(q, "doc", "📄 Upload handwritten answer (PDF / PNG / JPG) — optional", DOC_EXTS)
        elif q["type"] == "long":
            st.text_area(tr("Answer"), placeholder=tr("Write the detailed answer / derivation…"), height=180,
                         key=f"w_text_{qid}", label_visibility="collapsed")
            _file_slot(q, "doc", "📄 Upload handwritten answer script (PDF / PNG / JPG) — optional", DOC_EXTS)
        else:  # code
            st.text_area(tr("Code"), placeholder=tr("# Paste or type your Python code here (it is stored, never executed)"),
                         height=220, key=f"w_code_{qid}", label_visibility="collapsed")
            _file_slot(q, "code_file", "🐍 Upload code file (.py / .txt editor output)", CODE_EXTS)
            _file_slot(q, "doc", "🖼️ Upload output screenshot / report (PDF / PNG / JPG) — optional", DOC_EXTS)
        st.markdown(tr("<br>"), unsafe_allow_html=True)

    if st.button(tr("👀 Review My Answers →"), type="primary", **STRETCH):
        for p in _collect(questions):
            st.warning(tr(p))
        ss["stu_step"], ss["stu_primed"] = "review", False
        st.rerun()


# ------------------------------------------------------------------ step 2: review
def _preview_files(a):
    for slot, f in a.get("files", {}).items():
        kind = "Code file" if slot == "code_file" else "Document / image"
        st.markdown(trf("📎 **{0}:** `{1}` ({2:.1f} KB)", kind, f['name'], len(f['bytes']) / 1024))
        name = f["name"].lower()
        if name.endswith((".png", ".jpg", ".jpeg")):
            try:
                st.image(f["bytes"], width=380)
            except Exception:
                st.warning(tr("Preview not available for this file (it will still be submitted)."))
        elif name.endswith((".py", ".txt")):
            st.code(f["bytes"].decode("utf-8", errors="replace")[:5000], language="python")


def _render_review(store, t, questions, deadline):
    d = ss["stu_draft"]
    banner(tr("🔍 Review Before Final Submission"), tr("Check everything. You can still go back and change any answer."))
    _timer(deadline)
    name, roll = _identity(store)
    st.markdown(trf("**Name:** {0}  ·  **Roll No.:** {1}  ·  **Department:** {2}", name, roll, store.dept))
    st.markdown("---")
    missing = []
    for q in questions:
        a = d["answers"].get(str(q["id"]), {})
        _question_header(q)
        if not _is_answered(q, a):
            missing.append(q["number"])
            st.error(tr("⚠️ Not answered"))
        elif q["type"] == "mcq":
            st.success(trf("Selected: **{0}**", a['choice']))
        else:
            if a.get("text", "").strip():
                st.info(tr(a["text"]))
            if a.get("code", "").strip():
                st.code(a["code"], language="python")
            _preview_files(a)
        st.markdown(tr("<br>"), unsafe_allow_html=True)

    if missing:
        st.warning(trf("Unanswered question(s): {0}. You may still submit, but unanswered questions get zero.",
                       ", ".join(f"Q{m}" for m in missing)))
    confirm = st.checkbox(tr("✅ I confirm these answers are my own work and I want to submit them."), key="w_confirm")

    c1, c2 = st.columns(2)
    if c1.button(tr("✏️ Edit My Answers"), **STRETCH):
        ss["stu_step"], ss["stu_primed"] = "answer", False
        st.rerun()
    if c2.button(tr("🚀 Final Submit"), type="primary", disabled=not confirm, **STRETCH):
        _final_submit(store, t, questions)


def _final_submit(store, t, questions, auto=False):
    d = ss["stu_draft"]
    student = current_student(store.dept)
    if store.has_roster() and not student:
        st.error(tr("Your login session expired. Please sign in again — your answers are still here."))
        return
    name, roll = _identity(store)
    if store.submission_for(t["id"], roll):
        st.error(tr("A submission already exists for this roll number in this test. Please contact your faculty if this is a mistake."))
        return
    deadline = attempt_deadline(t, parse_dt(ss["stu_started"]))
    late = bool(deadline and now() > deadline + timedelta(seconds=LATE_GRACE_SECONDS))
    pin = None if student else f"{secrets.randbelow(10 ** 6):06d}"
    paper = [{**{k: q[k] for k in ("id", "number", "identifier", "type", "question", "options", "answer", "max_marks")},
              "co": q.get("co", "")}
             for q in sorted(questions, key=lambda q: natural_key(q["number"]))]
    marks, answers = {}, {}
    for q in questions:
        a = d["answers"].get(str(q["id"]), {"choice": None, "text": "", "code": "", "files": {}})
        answers[str(q["id"])] = {"choice": a["choice"], "text": a["text"], "code": a["code"], "files": {}}
        if q["type"] == "mcq":
            if not a["choice"]:
                marks[str(q["id"])] = 0.0
            else:
                marks[str(q["id"])] = q["max_marks"] if a["choice"] == q["answer"] else 0.0
    sid = store.add_submission({
        "department": store.dept, "student_name": name, "roll_no": roll, "timestamp": now_str(),
        "test_id": t["id"], "test_title": t["title"], "started_at": ss["stu_started"], "late": late, "auto_submitted": auto,
        "pin": hash_secret(pin, iterations=200_000) if pin else None, "paper": paper, "answers": answers,
        "marks": marks, "remarks": {}, "overall_feedback": "", "status": "submitted",
    })
    for q in questions:
        for slot, f in d["answers"].get(str(q["id"]), {}).get("files", {}).items():
            rel = store.save_upload(sid, q["id"], slot, f["name"], f["bytes"])
            answers[str(q["id"])]["files"][slot] = {"name": f["name"], "path": rel}
    store.update_submission(sid, {"answers": answers})
    mcq_total = sum(q["max_marks"] for q in questions if q["type"] == "mcq")
    ss["stu_result"] = {"id": sid, "pin": pin, "name": name, "mcq_got": max(0.0, sum(marks.values())),
                        "mcq_total": mcq_total, "celebrated": False, "late": late, "auto": auto, "test": t["title"]}
    ss["stu_step"] = "done"
    ss["stu_primed"] = False
    st.rerun()


# ------------------------------------------------------------------ step 3: done
def _render_done():
    r = ss["stu_result"]
    st.success(trf("🎉 Assessment submitted successfully, {0}!", r['name']))
    if r.get("auto"):
        st.warning(tr("⏰ Time was up, so your answers were submitted automatically."))
    if r.get("late"):
        st.warning(tr("⚠️ This submission arrived after the deadline and has been marked as late."))
    if not r["celebrated"]:
        st.balloons()
        r["celebrated"] = True
    st.markdown(trf("### Submission ID: `{0}`", r['id']))
    if r["pin"]:
        st.markdown(trf("<div class='pin-card'>YOUR PRIVATE ACCESS PIN<div class='pin'>{0}</div><div>Shown only once — you need <b>Submission ID + PIN</b> to download your report card.</div></div>", r['pin']),
                    unsafe_allow_html=True)
    else:
        st.info(tr("Your result will appear under **My Report Card** after your teacher finishes the evaluation."))
    if r["mcq_total"]:
        c1, c2 = st.columns(2)
        c1.metric(tr("MCQ marks (auto-graded)"), f"{r['mcq_got']:g} / {r['mcq_total']:g}")
        c2.metric(tr("Other answers"), tr("Awaiting faculty evaluation ⏳"))
    if r["pin"]:
        st.download_button(tr("📥 Download Submission Receipt"),
                           f"Submission ID: {r['id']}\nAccess PIN: {r['pin']}\nStudent: {r['name']}\n"
                           f"Keep this safe. Use both on the 'My Report Card' page once evaluation is finished.\n",
                           file_name=f"receipt_{r['id']}.txt", **STRETCH)
    if st.button(tr("🔄 Back to the test list"), **STRETCH):
        _reset()
        st.rerun()


# ------------------------------------------------------------------ entry points
def render_assessment(store):
    _init()
    if store.has_roster() and not current_student(store.dept):
        _render_login(store)
        return
    step = ss["stu_step"]
    if step == "done":
        _render_done()
    elif step in ("answer", "review"):
        t, questions, deadline = _test_context(store)
        if deadline and now() > deadline:
            if step == "answer":
                _collect(questions)
            _final_submit(store, t, questions, auto=True)
            return
        if step == "review":
            _render_review(store, t, questions, deadline)
        else:
            _render_answer(store, t, questions, deadline)
    else:
        _render_pick(store)


def _show_report(store, sub):
    sid = sub["submission_id"]
    t = totals(sub)
    st.success(trf("Report card ready for **{0}** (Roll {1})", sub['student_name'], sub['roll_no']))
    if sub.get("test_title"):
        st.caption(trf("Assessment: {0}", sub["test_title"]))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(tr("Marks"), f"{t['obtained']:.1f} / {t['max']:.1f}")
    c2.metric(tr("Percentage"), f"{t['percent']:.1f}%")
    c3.metric(tr("Grade"), t["grade"])
    c4.metric(tr("Result"), tr("PASS ✅") if t["passed"] else tr("FAIL ❌"))
    try:
        data = build_report_pdf(sub, store.dept)
        st.download_button(tr("📄 Download Official Report Card (PDF)"), data,
                           file_name=f"ReportCard_{sid}.pdf", mime="application/pdf", key=f"pdf_{sid}", **STRETCH)
        st.download_button(tr("🖨️ Printable report card — English + বাংলা (HTML)"),
                           build_report_html(sub, store.dept).encode("utf-8"),
                           file_name=f"ReportCard_{sid}.html", mime="text/html", key=f"html_{sid}", **STRETCH)
        st.caption(tr("Use the HTML version if the name or remarks are in Bengali: open it, then Print → Save as PDF."))
    except ImportError:
        st.error(tr("PDF support (reportlab) is not installed on the server."))


def _render_my_results(store, student):
    banner(tr("🎓 My Report Card"), trf("{0} · Roll {1}", student["name"], student["roll"]))
    mine = [s for s in store.submissions() if norm_roll(s["roll_no"]) == student["key"]]
    if not mine:
        st.info(tr("You have not submitted any test yet."))
        return
    rows, done = [], []
    for s in sorted(mine, key=lambda s: s["timestamp"]):
        t = totals(s)
        fin = s["status"] == "finalized"
        rows.append({"Test": s.get("test_title") or "—", "Submitted": s["timestamp"][:16],
                     "Status": tr("Finalised") if fin else tr("Pending"),
                     "Marks": f"{t['obtained']:.1f} / {t['max']:.1f}" if fin else "—",
                     "Percent": round(t["percent"], 1) if fin else None, "Grade": t["grade"] if fin else "—"})
        if fin:
            done.append((s, t))
    show_df(pd.DataFrame(rows))
    if done:
        c1, c2, c3 = st.columns(3)
        c1.metric(tr("Tests evaluated"), len(done))
        c2.metric(tr("Average"), f"{sum(t['percent'] for _, t in done) / len(done):.1f}%")
        c3.metric(tr("Best score"), f"{max(t['percent'] for _, t in done):.1f}%")
        if len(done) >= 2:
            st.markdown(tr("**Your progress across tests (%)**"))
            st.line_chart(pd.DataFrame({"%": [t["percent"] for _, t in done]},
                                       index=[f"{i + 1}. {s.get('test_title') or '—'}" for i, (s, _) in enumerate(done)]),
                          color="#00e5ff")
        by_id = {s["submission_id"]: s for s, _ in done}
        pick = st.selectbox(tr("Choose a report card"), list(by_id), key=f"res_pick_{ss.get('lang', 'en')}",
                            format_func=lambda i: f"{by_id[i].get('test_title') or '—'} · {by_id[i]['timestamp'][:10]}")
        _show_report(store, by_id[pick])
    else:
        st.info(tr("⏳ Your answers are received, but the faculty has not finalised the evaluation yet."))


def render_report_card(store):
    student = current_student(store.dept)
    if store.has_roster():
        if not student:
            _render_login(store)
        else:
            _render_my_results(store, student)
        return
    banner(tr("🎓 My Report Card"), tr("Enter the Submission ID and PIN you received after submitting"))
    with st.form("card_lookup"):
        sid = st.text_input(tr("Submission ID"), placeholder=trf("e.g. {0}-0001", DEPT_CODES.get(store.slug, store.slug[:3].upper()))).strip().upper()
        pin = st.text_input(tr("Access PIN"), type="password", max_chars=6)
        go = st.form_submit_button(tr("🔎 Find My Report Card"), **STRETCH)
    if go:
        key = f"pin:{store.slug}:{sid}"
        wait = lock_remaining(key)
        sub = store.get_submission(sid) if sid else None
        if wait:
            st.error(trf("Too many wrong PINs. Try again in {0} minute(s).", wait // 60 + 1))
        elif not sub or not sub.get("pin") or not verify_secret(pin, sub["pin"]):
            register_failure(key if sub else f"pin:{store.slug}:unknown")
            st.error(tr("Submission ID or PIN is incorrect."))
        else:
            clear_failures(key)
            ss["card_sid"] = sid
    sid = ss.get("card_sid")
    sub = store.get_submission(sid) if sid else None
    if sub:
        if sub["status"] != "finalized":
            st.info(tr("⏳ Your answers are received, but the faculty has not finalised the evaluation yet."))
        else:
            _show_report(store, sub)


# ======================================================================
# VIEWS/MATERIALS — Syllabus & study materials + chapter search + Free-Tier Gemini study guide.
# ======================================================================
def _fmt_size(n):
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def _sem_label(code):
    return tr("General") if code == "General" else trf("Semester {0}", code)


def _cat_label(code):
    return tr(MATERIAL_CATEGORIES.get(code, code))


@st.cache_data(max_entries=6, ttl=900, show_spinner=False)
def _material_bytes(dept, mid, stamp):
    return DeptStore(dept).read_material(mid)


# ------------------------------------------------------------------ preview (PDF pages, images, text, Word, PowerPoint)
@st.cache_data(max_entries=40, ttl=900, show_spinner=False)
def _pdf_page(dept, mid, stamp, page):
    """(PNG of one PDF page, total pages). `page` is 0-based. Drawn on the server, so it works in every browser."""
    data = _material_bytes(dept, mid, stamp)
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        n = len(pdf)
        img = pdf[min(page, n - 1)].render(scale=1.5).to_pil()
    except ImportError:                              # fall back to poppler (packages.txt) when pypdfium2 is missing
        from pdf2image import convert_from_bytes, pdfinfo_from_bytes
        n = int(pdfinfo_from_bytes(data)["Pages"])
        img = convert_from_bytes(data, dpi=110, first_page=page + 1, last_page=page + 1)[0]
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue(), n


@st.cache_data(max_entries=40, ttl=300, show_spinner=False)
def _material_link(dept, mid, stamp):
    return DeptStore(dept).material_link(mid)


def _office_text(data, kind):
    """Plain text of a .docx / .pptx (no pictures or layout). Returns '' when nothing can be read."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 40 * 1024 * 1024:      # refuse zip bombs
                return ""
            if kind == "docx":
                ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                root = ET.fromstring(z.read("word/document.xml"))
                paras = ["".join(t.text or "" for t in p.iter(ns + "t")) for p in root.iter(ns + "p")]
                return "\n\n".join(p for p in paras if p.strip())
            ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                           key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
            out = []
            for i, n in enumerate(names, 1):
                text = " ".join(t.text or "" for t in ET.fromstring(z.read(n)).iter(ns + "t")).strip()
                out.append(f"[{tr('Slide')} {i}]  {text}")
            return "\n\n".join(out)
    except Exception:
        return ""


# ------------------------------------------------------------------ chapter indexing & topic search (zero API cost)
_CHAPTER_HEADING_RX = re.compile(
    r"^(?:chapter|unit|module|part|lesson|section|অধ্যায়|একক)\s+[\dIVXLCDM]+(?:[:.\-\s]+.{1,80})?$",
    re.I,
)
_NUM_HEADING_RX = re.compile(r"^\d{1,2}(?:\.\d{1,2})?\s+[A-Z][A-Za-z0-9 ,\-:&/()]{3,70}$")


def _extract_pdf_pages_and_toc(data):
    """Return (pages_text_list, toc_list) using PyMuPDF first, then pypdfium2/pypdf."""
    pages_text, toc_list = [], []
    try:
        import fitz
        doc = fitz.open(stream=data, filetype="pdf")
        for item in doc.get_toc(simple=True) or []:
            lvl, title, pno = item[0], str(item[1] or "").strip(), int(item[2] or 1)
            if title and lvl <= 2 and 1 <= pno <= len(doc):
                toc_list.append((title, pno))
        for page in doc:
            pages_text.append((page.get_text("text") or "").strip())
        return pages_text, toc_list
    except ImportError:
        pass
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        for i in range(len(pdf)):
            tp = pdf[i].get_textpage()
            pages_text.append((tp.get_text_range() or "").strip())
        return pages_text, []
    except Exception:
        pass
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        for page in reader.pages:
            pages_text.append((page.extract_text() or "").strip())
        return pages_text, []
    except Exception:
        return [], []


def _detect_chapters(pages_text, toc_list=None):
    """Build chapter ranges [{title, start_page, end_page}] and per-page records."""
    n = len(pages_text)
    if n == 0:
        return [], []
    raw_hits = list(toc_list or [])
    if not raw_hits:
        for idx, txt in enumerate(pages_text, 1):
            for line in txt.splitlines()[:18]:
                s = re.sub(r"\s+", " ", line).strip()
                if 4 <= len(s) <= 95 and (_CHAPTER_HEADING_RX.match(s) or _NUM_HEADING_RX.match(s)):
                    raw_hits.append((s, idx))
                    break
    # Deduplicate by start_page keeping the earliest meaningful title
    seen_pages, cleaned = set(), []
    for title, pno in sorted(raw_hits, key=lambda x: x[1]):
        pno = max(1, min(n, int(pno)))
        if pno not in seen_pages:
            seen_pages.add(pno)
            cleaned.append((title[:100], pno))
    if not cleaned:
        if n <= 10:
            cleaned = [(f"Full Document (Pages 1–{n})" if n > 1 else "Page 1", 1)]
        else:
            cleaned = [(f"Section {i // 10 + 1} (Pages {i + 1}–{min(n, i + 10)})", i + 1) for i in range(0, n, 10)]

    chapters = []
    for i, (title, start) in enumerate(cleaned[:60]):
        end = (cleaned[i + 1][1] - 1) if i + 1 < len(cleaned[:60]) else n
        end = max(start, min(n, end))
        chapters.append({"title": title, "start_page": start, "end_page": end})

    def chapter_for(pno):
        for ch in chapters:
            if ch["start_page"] <= pno <= ch["end_page"]:
                return ch["title"]
        return chapters[0]["title"]

    pages = [
        {
            "page": idx,
            "chapter": chapter_for(idx),
            "text": re.sub(r"[ \t]+", " ", txt).strip()[:MAX_PAGE_INDEX_CHARS],
        }
        for idx, txt in enumerate(pages_text, 1)
    ]
    return chapters, pages


def _chunk_text_pages(text, chunk_chars=2200):
    """Split plain text into page-sized chunks on paragraph boundaries."""
    paras = [p.strip() for p in re.split(r"\n{2,}", text or "") if p.strip()]
    if not paras:
        return []
    pages, cur, cur_len = [], [], 0
    for p in paras:
        if cur and cur_len + len(p) > chunk_chars:
            pages.append("\n\n".join(cur))
            cur, cur_len = [], 0
        cur.append(p)
        cur_len += len(p) + 2
    if cur:
        pages.append("\n\n".join(cur))
    return pages


def _build_material_index(data, filename, title=""):
    """Extract searchable page text and chapters from PDF, DOCX, PPTX, or text files."""
    ext = Path(filename or "").suffix.lower().lstrip(".")
    pages_text, toc_list = [], []
    if ext == "pdf":
        pages_text, toc_list = _extract_pdf_pages_and_toc(data)
    elif ext in ("docx", "pptx"):
        txt = _office_text(data, ext)
        if ext == "pptx" and txt:
            pages_text = [blk.strip() for blk in txt.split("\n\n") if blk.strip()]
            toc_list = [(blk.splitlines()[0][:80], i) for i, blk in enumerate(pages_text, 1)]
        elif txt:
            pages_text = _chunk_text_pages(txt)
    elif ext in ("txt", "md", "csv", "py"):
        txt = data.decode("utf-8", errors="replace")
        pages_text = _chunk_text_pages(txt)
    else:
        return None

    if not any(p.strip() for p in pages_text):
        return None
    chapters, pages = _detect_chapters(pages_text, toc_list)
    return {
        "source": "auto",
        "title": title or filename,
        "indexed_at": now_str(),
        "total_pages": len(pages),
        "chapters": chapters,
        "pages": pages,
    }


def _parse_manual_toc_index(outline_text, title=""):
    """Turn a teacher-pasted chapter/topic outline into a searchable index (ideal for Drive/scanned books)."""
    lines = [ln.strip() for ln in (outline_text or "").splitlines() if ln.strip()]
    if not lines:
        return None
    chapters, pages = [], []
    for idx, ln in enumerate(lines, 1):
        m = re.search(r"(?:pp?\.?|pages?)\s*(\d+)\s*[-–]\s*(\d+)", ln, re.I)
        if m:
            sp, ep = int(m.group(1)), max(int(m.group(1)), int(m.group(2)))
        else:
            m_single = re.search(r"(?:p\.?|page)\s*(\d+)", ln, re.I)
            sp = ep = int(m_single.group(1)) if m_single else idx
        ch_title = ln.split(":", 1)[0].strip()[:90]
        chapters.append({"title": ch_title, "start_page": sp, "end_page": ep})
        pages.append({"page": sp, "chapter": ch_title, "text": ln})
    total_pages = max([c["end_page"] for c in chapters], default=len(pages))
    return {
        "source": "manual_outline",
        "title": title,
        "indexed_at": now_str(),
        "total_pages": total_pages,
        "chapters": chapters,
        "pages": pages,
    }


def _drive_download_url(url):
    """Convert a public Google Drive view/open URL into a direct download URL."""
    m = re.search(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", url)
    if not m:
        m = re.search(r"drive\.google\.com/open\?id=([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}", "pdf"
    return url, Path(url.split("?")[0]).suffix.lower().lstrip(".") or "pdf"


def _try_fetch_external_material(url, max_bytes=MAX_MATERIAL_MB * 1024 * 1024):
    """Best-effort download of a public external PDF/doc under max_bytes for one-time indexing."""
    dl_url, guess_ext = _drive_download_url(url.strip())
    try:
        r = requests.get(dl_url, timeout=20, stream=True)
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            return None, "Link points to an HTML/login page rather than a direct downloadable file."
        if "pdf" in ctype:
            guess_ext = "pdf"
        elif "wordprocessingml" in ctype:
            guess_ext = "docx"
        elif "presentationml" in ctype:
            guess_ext = "pptx"
        buf = io.BytesIO()
        total = 0
        for chunk in r.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > max_bytes:
                return None, f"External file exceeds {MAX_MATERIAL_MB} MB auto-index cap."
            buf.write(chunk)
        return buf.getvalue(), guess_ext
    except Exception as exc:
        return None, str(exc)


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it",
    "of", "on", "or", "that", "the", "this", "to", "what", "where", "which", "with",
}


def _snippet_for(text, terms, width=240):
    low = text.lower()
    pos = -1
    for t in terms:
        pos = low.find(t)
        if pos != -1:
            break
    if pos == -1:
        return text[:width].strip() + ("…" if len(text) > width else "")
    start = max(0, pos - 70)
    end = min(len(text), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end].replace("\n", " ").strip() + suffix


def _search_material_index(index_doc, query, max_hits=8):
    """Score indexed pages for a topic query. Returns [{chapter, page, score, snippet}]."""
    if not index_doc or not query.strip():
        return []
    q_low = query.strip().lower()
    raw_terms = [t for t in re.findall(r"[A-Za-z0-9\u0980-\u09FF]+", q_low) if t not in _STOPWORDS and (len(t) > 1 or t.isalnum())]
    terms = raw_terms or [q_low]
    hits = []
    for p in index_doc.get("pages", []):
        txt = p.get("text") or ""
        ch = p.get("chapter") or ""
        txt_low = txt.lower()
        ch_low = ch.lower()
        score = 0.0
        if q_low in ch_low:
            score += 12.0
        if q_low in txt_low:
            score += 10.0
        matched = 0
        for t in terms:
            in_ch = ch_low.count(t)
            in_txt = txt_low.count(t)
            if in_ch or in_txt:
                matched += 1
                score += min(in_ch, 3) * 4.0 + min(in_txt, 8) * 1.5
        if score > 0 and (matched == len(terms) or len(terms) == 1 or score >= 6.0):
            hits.append({
                "chapter": ch,
                "page": int(p.get("page") or 1),
                "score": round(score, 2),
                "snippet": _snippet_for(txt or ch, [q_low] + terms),
            })
    hits.sort(key=lambda h: (-h["score"], h["page"]))
    # Keep best hits without flooding from consecutive pages of the same chapter unless distinct
    out, ch_counts = [], {}
    for h in hits:
        c = h["chapter"]
        if ch_counts.get(c, 0) < 2:
            out.append(h)
            ch_counts[c] = ch_counts.get(c, 0) + 1
        if len(out) >= max_hits:
            break
    return out


def _get_section_text(index_doc, start_page, end_page):
    """Extract indexed text across [start_page, end_page], capped to MAX_SECTION_CHARS."""
    parts, total = [], 0
    for p in index_doc.get("pages", []):
        pno = int(p.get("page") or 0)
        if start_page <= pno <= end_page:
            txt = (p.get("text") or "").strip()
            if not txt:
                continue
            block = f"[Page {pno}]\n{txt}"
            if total + len(block) > MAX_SECTION_CHARS:
                remain = MAX_SECTION_CHARS - total
                if remain > 200:
                    parts.append(block[:remain] + "…")
                break
            parts.append(block)
            total += len(block) + 2
    return "\n\n".join(parts)


# ------------------------------------------------------------------ Free-Tier Gemini study guide + Mermaid diagram
def _parse_json_response(raw_text):
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("Model returned an empty response body.")
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
        txt = txt.strip()
    if not txt:
        raise ValueError("Model returned an empty response after stripping code fences.")
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, re.S)
        if m:
            return json.loads(m.group(0))
        raise ValueError(f"Model did not return valid JSON: {txt[:200]!r}")


def _has_ai_key():
    """Return True if either OpenRouter or Gemini API key is configured in Secrets / env."""
    return bool((_secret("OPENROUTER_API_KEY") or "").strip() or (_secret("GEMINI_API_KEY") or "").strip())


def _call_gemini_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Call Gemini REST API to produce a summary, Mermaid diagram, and worked-example guide."""
    api_key = (_secret("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY_MISSING")

    lang_instr = (
        "Write all explanations, headings, and example prose in clear Bengali (বাংলা), keeping technical terms and LaTeX math standard."
        if out_lang == "bn"
        else "Write in clear, student-friendly English."
    )
    prompt = f"""You are a helpful college professor creating a study guide from a textbook/material section.
{lang_instr}

Book / Material: {material_title}
Section: {section_title}

Return ONLY valid JSON with these exact 4 string keys:
1. "summary_markdown": Concise bullet-point summary of the section, including key definitions and formulas in LaTeX ($...$ or $$...$$).
2. "illustration_title": A short title for a conceptual diagram illustrating this section.
3. "mermaid_diagram": Valid Mermaid syntax (flowchart TD or flowchart LR or sequenceDiagram) visualizing the core concepts, workflow, or relationships in this section. Always quote node labels like A["Step 1 (Formula)"] and avoid HTML tags so it renders cleanly.
4. "study_guide_markdown": A structured guide containing:
   - Intuitive explanation ("Big Picture")
   - 2 or 3 worked examples with step-by-step solutions (basic to exam level)
   - 2 quick self-check practice questions with brief answers at the bottom.

Section text:
{section_text}
"""
    configured = _secret("GEMINI_MODEL")
    models = ([str(configured)] if configured else []) + [
        m for m in GEMINI_FALLBACK_MODELS if m != str(configured)
    ]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
    }
    last_err = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r = requests.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=payload,
                timeout=45,
            )
        except requests.RequestException as exc:
            last_err = f"Network error: {exc}"
            continue
        if r.status_code == 404:
            last_err = f"Model {model} unavailable"
            continue
        if r.status_code == 429:
            raise RuntimeError("Gemini rate limit reached (HTTP 429). Please wait a minute and try again.")
        if r.status_code != 200 or not r.text.strip():
            raise RuntimeError(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
        try:
            data = r.json()
        except ValueError as exc:
            last_err = f"Gemini model {model} returned invalid JSON: {exc}"
            continue
        text = "".join(
            p.get("text", "")
            for p in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        )
        parsed = _parse_json_response(text)
        return {
            "model": model,
            "summary_markdown": str(parsed.get("summary_markdown") or "").strip(),
            "illustration_title": str(parsed.get("illustration_title") or section_title).strip(),
            "mermaid_diagram": str(parsed.get("mermaid_diagram") or "").strip(),
            "study_guide_markdown": str(parsed.get("study_guide_markdown") or "").strip(),
            "created_at": now_str(),
        }
    raise RuntimeError(last_err or "Could not reach any Gemini model.")


def _call_openrouter_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Call OpenRouter chat completions using free-tier models to produce a study guide."""
    api_key = (_secret("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY_MISSING")

    lang_instr = (
        "Write all explanations, headings, and example prose in clear Bengali (বাংলা), keeping technical terms and LaTeX math standard."
        if out_lang == "bn"
        else "Write in clear, student-friendly English."
    )
    prompt = f"""You are a helpful college professor creating a study guide from a textbook/material section.
{lang_instr}

Book / Material: {material_title}
Section: {section_title}

Return ONLY valid JSON with these exact 4 string keys:
1. "summary_markdown": Concise bullet-point summary of the section, including key definitions and formulas in LaTeX ($...$ or $$...$$).
2. "illustration_title": A short title for a conceptual diagram illustrating this section.
3. "mermaid_diagram": Valid Mermaid syntax (flowchart TD or flowchart LR or sequenceDiagram) visualizing the core concepts, workflow, or relationships in this section. Always quote node labels like A["Step 1 (Formula)"] and avoid HTML tags so it renders cleanly.
4. "study_guide_markdown": A structured guide containing:
   - Intuitive explanation ("Big Picture")
   - 2 or 3 worked examples with step-by-step solutions (basic to exam level)
   - 2 quick self-check practice questions with brief answers at the bottom.

Section text:
{section_text}
"""
    configured = _secret("OPENROUTER_MODEL")
    models = ([str(configured)] if configured else []) + [
        m for m in OPENROUTER_FREE_MODELS if m != str(configured)
    ]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "Academia Study Guide",
    }
    referer = _secret("OPENROUTER_REFERER")
    if referer:
        headers["HTTP-Referer"] = str(referer).strip()

    last_err = None
    for model in models:
        payload = {
            "model": model,
            "temperature": 0.3,
            "messages": [
                {
                    "role": "system",
                    "content": "You return only valid JSON with keys summary_markdown, illustration_title, mermaid_diagram, and study_guide_markdown.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        try:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=60,
            )
        except requests.RequestException as exc:
            last_err = f"Network error: {exc}"
            continue

        if r.status_code in (404, 429, 502, 503):
            last_err = f"Model {model} returned HTTP {r.status_code}"
            continue
        if r.status_code != 200 or not r.text.strip():
            raise RuntimeError(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}")

        try:
            data = r.json()
        except ValueError as exc:
            last_err = f"Model {model} returned invalid JSON: {exc}"
            continue
        choices = data.get("choices") or []
        msg = choices[0].get("message", {}) if choices else {}
        content = msg.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        parsed = _parse_json_response(content)
        used_model = data.get("model") or model
        return {
            "model": used_model,
            "summary_markdown": str(parsed.get("summary_markdown") or "").strip(),
            "illustration_title": str(parsed.get("illustration_title") or section_title).strip(),
            "mermaid_diagram": str(parsed.get("mermaid_diagram") or "").strip(),
            "study_guide_markdown": str(parsed.get("study_guide_markdown") or "").strip(),
            "created_at": now_str(),
        }

    raise RuntimeError(last_err or "Could not reach any OpenRouter free model.")


def _generate_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Try OpenRouter first when configured, else fall back to Gemini."""
    errors = []
    if (_secret("OPENROUTER_API_KEY") or "").strip():
        try:
            return _call_openrouter_study_guide(material_title, section_title, section_text, out_lang=out_lang)
        except Exception as exc:
            errors.append(f"OpenRouter: {exc}")
    if (_secret("GEMINI_API_KEY") or "").strip():
        try:
            return _call_gemini_study_guide(material_title, section_title, section_text, out_lang=out_lang)
        except Exception as exc:
            errors.append(f"Gemini: {exc}")
    if errors:
        raise RuntimeError(" | ".join(errors))
    raise RuntimeError("NO_AI_KEY_CONFIGURED")

def _render_mermaid(mermaid_code, height=380):
    """Render a Mermaid diagram safely in an iframe using dark neon-friendly styling."""
    if not mermaid_code or not mermaid_code.strip():
        return
    code_json = json.dumps(mermaid_code.strip())
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
  html,body{{margin:0;padding:8px;background:#120628;color:#e9e4ff;font-family:sans-serif;overflow:auto;}}
  #box{{display:flex;justify-content:center;align-items:center;min-height:180px;}}
  svg{{max-width:100%;height:auto;}}
</style>
</head><body>
<div id="box"><div id="m" class="mermaid"></div></div>
<script type="module">
  import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
  const el = document.getElementById('m');
  el.textContent = {code_json};
  mermaid.initialize({{ startOnLoad: false, theme: 'dark', securityLevel: 'strict' }});
  try {{
    await mermaid.run({{ nodes: [el] }});
  }} catch (e) {{
    el.innerHTML = '<pre style="color:#ffd400;white-space:pre-wrap;"></pre>';
    el.firstChild.textContent = {code_json};
  }}
</script></body></html>"""
    render_html(html, height)


def _local_extractive_summary(section_text, section_title):
    """Zero-API fallback preview when GEMINI_API_KEY is not configured."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in section_text.splitlines() if ln.strip() and not ln.startswith("[Page ")]
    kept = []
    for ln in lines:
        if len(ln) >= 35 and ln not in kept:
            kept.append(ln)
        if len(kept) >= 8:
            break
    bullets = "\n".join(f"- {ln}" for ln in kept) if kept else section_text[:600]
    return f"### {section_title}\n\n{bullets}"


def _guide_markdown_export(material_title, section_title, pages_label, guide):
    parts = [
        f"# {material_title}",
        f"## {section_title} ({pages_label})",
        "",
        "### Summary",
        guide.get("summary_markdown", ""),
    ]
    if guide.get("mermaid_diagram"):
        parts += ["", f"### Illustration: {guide.get('illustration_title', '')}", "```mermaid", guide["mermaid_diagram"], "```"]
    parts += ["", "### Study Guide & Worked Examples", guide.get("study_guide_markdown", "")]
    return "\n".join(parts)


def _jump_to_material_page(mid, page_num, chapter_title="", lcode="en"):
    ss[f"mat_cat_{lcode}"] = "all"
    ss[f"mat_sem_{lcode}"] = "all"
    ss["mat_q"] = ""
    ss[f"mat_choice_{lcode}"] = mid
    ss[f"pv_pg_{mid}_{lcode}"] = max(1, int(page_num))
    if chapter_title:
        ss[f"guide_prefill_{mid}"] = chapter_title


def _preview(store, m, mid, data):
    name = m["filename"].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext == "pdf":
        try:
            _, n = _pdf_page(store.dept, mid, m["uploaded_at"], 0)
            page = 1
            if n > 1:
                c1, c2 = st.columns([1, 3])
                page = c1.number_input(tr("Page"), 1, n, 1, key=f"pv_pg_{mid}_{lang()}")
                c2.markdown("<br>", unsafe_allow_html=True)
                c2.caption(trf("of {0} page(s)", n))
            png, _ = _pdf_page(store.dept, mid, m["uploaded_at"], int(page) - 1)
            st.image(png, caption=trf("Page {0}", int(page)))

            with st.expander(tr("📸 Save page screenshot(s)"), expanded=False):
                selected_pages = st.multiselect(
                    tr("Choose page(s) to save"),
                    options=list(range(1, n + 1)),
                    default=[int(page)],
                    key=f"mat_screenshot_pages_{mid}_{lang()}",
                )
                if selected_pages:
                    if len(selected_pages) == 1:
                        shot, _ = _pdf_page(store.dept, mid, m["uploaded_at"], selected_pages[0] - 1)
                        st.download_button(
                            tr("⬇️ Download page as PNG"), shot,
                            file_name=f"{Path(m['filename']).stem}_page_{selected_pages[0]}.png",
                            mime="image/png", key=f"mat_shot_png_{mid}_{selected_pages[0]}",
                            **STRETCH,
                        )
                    else:
                        shots = io.BytesIO()
                        with zipfile.ZipFile(shots, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                            for selected_page in selected_pages:
                                page_png, _ = _pdf_page(store.dept, mid, m["uploaded_at"], selected_page - 1)
                                archive.writestr(
                                    f"{Path(m['filename']).stem}_page_{selected_page}.png", page_png
                                )
                        st.download_button(
                            tr("⬇️ Download selected pages as PNGs (ZIP)"), shots.getvalue(),
                            file_name=f"{Path(m['filename']).stem}_selected_pages.zip",
                            mime="application/zip", key=f"mat_shot_zip_{mid}_{lang()}",
                            **STRETCH,
                        )
                else:
                    st.caption(tr("Select at least one page to enable downloading."))
        except Exception:
            st.warning(tr("Preview not available for this PDF (it may be password-protected or damaged). Please download it."))
        link = _material_link(store.dept, mid, m["uploaded_at"])
        if link:
            st.link_button(tr("🔗 Open the full PDF in a new tab"), link)
    elif ext in ("png", "jpg", "jpeg"):
        try:
            st.image(data, width=700)
        except Exception:
            st.warning(tr("Preview not available for this image."))
    elif ext in ("txt", "py", "csv", "json", "md"):
        st.code(data.decode("utf-8", errors="replace")[:20000], language="python" if ext == "py" else "text")
    elif ext in ("docx", "pptx"):
        text = _office_text(data, ext)
        if text:
            st.caption(tr("Showing the text only (pictures and formatting are not shown)."))
            st.code(text[:12000], language="text", wrap_lines=True)
        else:
            st.info(tr("Direct preview is not available for this file type."))
    else:
        st.info(tr("Direct preview is not available for this file type."))


def _ensure_index_ui(store, m, mid, data):
    """Return existing index or let the user trigger local indexing on demand."""
    idx = store.material_index(mid)
    if idx is not None:
        return idx
    is_ext = bool(m.get("external_url") or m.get("storage") == "external")
    if is_ext:
        st.info("This external Drive/web item has not been indexed yet. A teacher can add a chapter outline or auto-index a public link under Upload Materials → Manage.")
        return None
    if data is not None and st.button(tr("📇 Index this material for chapter search"), key=f"idx_btn_{mid}", **STRETCH):
        with st.spinner("Indexing chapters and pages…"):
            idx = _build_material_index(data, m.get("filename") or "", m.get("title") or "")
        if idx:
            store.save_material_index(mid, idx)
            st.success(f"Indexed {idx['total_pages']} page(s) and {len(idx['chapters'])} chapter(s)/section(s).")
            st.rerun()
        else:
            st.warning("Could not extract text from this file (it may be a scanned image PDF or an unsupported format).")
    return None


def _render_study_assistant(store, m, mid, idx):
    """Chapter finder + Free-Tier Gemini section summary, Mermaid illustration & worked-example guide."""
    st.markdown("---")
    st.markdown(f"### {tr('✨ Study Guide & Chapter Assistant')}")
    chapters = idx.get("chapters", [])
    total_pages = max(1, int(idx.get("total_pages") or 1))
    is_ext = bool(m.get("external_url") or m.get("storage") == "external")

    t_find, t_guide = st.tabs([tr("📑 Chapters & Topic Search"), tr("✨ Summarise, Illustrate & Examples")])

    with t_find:
        if chapters:
            with st.expander(f"📚 Chapters / Sections ({len(chapters)})", expanded=False):
                for ch in chapters:
                    c1, c2 = st.columns([3.5, 1.3])
                    c1.markdown(f"**{ch['title']}** · Pages {ch['start_page']}–{ch['end_page']}")
                    if not is_ext:
                        c2.button(
                            trf("📖 Open & Jump to Page {0}", ch["start_page"]),
                            key=f"ch_jmp_{mid}_{ch['start_page']}",
                            on_click=_jump_to_material_page,
                            args=(mid, ch["start_page"], ch["title"], lang()),
                            **STRETCH,
                        )
        q_in = st.text_input(
            tr("Search inside this material"),
            placeholder=tr("Type a topic, keyword, or concept (e.g. Gauss law, recursion, photosynthesis)"),
            key=f"mat_in_q_{mid}",
        ).strip()
        if q_in:
            hits = _search_material_index(idx, q_in)
            if not hits:
                st.warning(tr("No indexed content matches that topic yet. Try simpler keywords or index unindexed books below."))
            else:
                for i, h in enumerate(hits):
                    with st.container(border=True):
                        st.markdown(f"**{h['chapter']}** · Page {h['page']}")
                        st.caption(h["snippet"])
                        if not is_ext:
                            st.button(
                                trf("📖 Open & Jump to Page {0}", h["page"]),
                                key=f"in_jmp_{mid}_{i}_{h['page']}",
                                on_click=_jump_to_material_page,
                                args=(mid, h["page"], h["chapter"], lang()),
                            )

    with t_guide:
        mode = "chapter"
        if chapters:
            ch_labels = [f"{c['title']} (pp. {c['start_page']}–{c['end_page']})" for c in chapters]
            prefill = ss.get(f"guide_prefill_{mid}")
            def_idx = next((i for i, c in enumerate(chapters) if c["title"] == prefill), 0)
            pick_mode = st.radio("Select by", [tr("Choose chapter or section"), tr("Custom page range")],
                                 horizontal=True, key=f"sg_mode_{mid}_{lang()}")
            if pick_mode == tr("Choose chapter or section"):
                sel_label = st.selectbox(tr("Choose chapter or section"), ch_labels, index=def_idx, key=f"sg_ch_{mid}_{lang()}")
                ch = chapters[ch_labels.index(sel_label)]
                sp, ep, sec_title = ch["start_page"], ch["end_page"], ch["title"]
            else:
                mode = "range"
        if not chapters or mode == "range":
            c1, c2 = st.columns(2)
            sp = int(c1.number_input(tr("Start page"), 1, total_pages, 1, key=f"sg_sp_{mid}"))
            ep = int(c2.number_input(tr("End page"), sp, total_pages, min(total_pages, sp + 9), key=f"sg_ep_{mid}"))
            sec_title = f"Pages {sp}–{ep}"

        guide_key = hashlib.sha1(f"{sec_title}|{sp}|{ep}|{lang()}".encode("utf-8")).hexdigest()[:16]
        cached = store.study_guide(mid, guide_key)
        section_text = _get_section_text(idx, sp, ep)

        if not section_text.strip():
            st.warning("No readable text is indexed for this page range.")
            return

        if cached:
            st.caption(f"Loaded saved study guide ({cached.get('created_at', '')[:16]} · {cached.get('model', 'cached')} — 0 API calls used)")
        elif not _has_ai_key():
            st.info(
                "To unlock AI summaries, Mermaid diagrams, and worked examples, "
                "add `OPENROUTER_API_KEY` or `GEMINI_API_KEY` to Streamlit Secrets. "
                "Showing a local extractive preview below in the meantime."
            )
            st.markdown(_local_extractive_summary(section_text, sec_title))

        btn_label = "🔄 Regenerate Study Guide" if cached else tr("✨ Generate Summary, Illustration & Guide")
        if _has_ai_key() and st.button(btn_label, type="primary", key=f"sg_go_{mid}_{guide_key}", **STRETCH):
            wait = GUIDE_COOLDOWN_SEC - (time.time() - ss.get("sg_last_call", 0))
            if wait > 0:
                st.warning(f"Please wait {int(wait) + 1}s before generating another uncached guide (protects the Free Tier quota).")
            else:
                try:
                    with st.spinner(tr("Generating summary, illustration and worked examples…")):
                        guide = _generate_study_guide(m["title"], sec_title, section_text, out_lang=lang())
                    store.save_study_guide(mid, guide_key, guide)
                    ss["sg_last_call"] = time.time()
                    cached = guide
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

        if cached:
            st.markdown(f"#### {tr('📝 Section Summary')}")
            st.markdown(cached.get("summary_markdown") or "")
            if cached.get("mermaid_diagram"):
                st.markdown(f"#### {tr('🎨 Conceptual Illustration')}: {cached.get('illustration_title', sec_title)}")
                _render_mermaid(cached["mermaid_diagram"], height=390)
                with st.expander("View diagram code (Mermaid)", expanded=False):
                    st.code(cached["mermaid_diagram"], language="mermaid")
            st.markdown(f"#### {tr('📘 Study Guide & Worked Examples')}")
            st.markdown(cached.get("study_guide_markdown") or "")
            md_blob = _guide_markdown_export(m["title"], sec_title, f"Pages {sp}–{ep}", cached)
            st.download_button(
                tr("📥 Download Study Guide (.md)"),
                md_blob.encode("utf-8"),
                file_name=f"{slugify(m['title'])}_{slugify(sec_title)[:30]}_guide.md",
                mime="text/markdown",
                key=f"sg_dl_{mid}_{guide_key}",
                **STRETCH,
            )


# ------------------------------------------------------------------ students (and everyone): browse + search + download
def render_study_materials(store):
    banner(tr("📚 Study Materials & Syllabus"),
           trf("Department of {0} — pick a folder, choose a material and download", store.dept))
    mats = store.materials()
    if not mats:
        st.info(tr("No study materials have been uploaded for this department yet. Please check back later."))
        return

    c1, c2, c3 = st.columns([2, 1.4, 2])
    cat = c1.selectbox(tr("Folder"), ["all"] + list(MATERIAL_CATEGORIES), key=f"mat_cat_{lang()}",
                       format_func=lambda c: tr("All folders") if c == "all" else "📁 " + _cat_label(c))
    sem = c2.selectbox(tr("Semester"), ["all"] + SEMESTERS, key=f"mat_sem_{lang()}",
                       format_func=lambda c: tr("All semesters") if c == "all" else _sem_label(c))
    q = c3.text_input(tr("Search title or subject"), key="mat_q").strip().lower()

    shown = [m for m in mats
             if (cat == "all" or m["category"] == cat) and (sem == "all" or m["semester"] == sem)
             and (not q or q in m["title"].lower() or q in m.get("subject", "").lower())]
    st.caption(trf("{0} material(s) found", len(shown)))

    # Global inside-book chapter & topic search
    with st.expander(tr("🔎 Find a Chapter or Topic Inside Books & Materials"), expanded=False):
        s_col1, s_col2 = st.columns([3, 1.5])
        topic_q = s_col1.text_input(
            tr("Type a topic, keyword, or concept (e.g. Gauss law, recursion, photosynthesis)"),
            key="mat_global_topic_q",
        ).strip()
        all_folders = s_col2.checkbox(tr("Search across all folders"), value=True, key="mat_global_all_folders")
        if topic_q:
            pool = mats if all_folders else shown
            indexes = store.all_material_indexes()
            global_hits = []
            for item in pool:
                idx_doc = indexes.get(item["id"])
                if not idx_doc:
                    continue
                for h in _search_material_index(idx_doc, topic_q, max_hits=3):
                    global_hits.append((item, h))
            global_hits.sort(key=lambda pair: -pair[1]["score"])
            if not global_hits:
                st.info(tr("No indexed content matches that topic yet. Try simpler keywords or index unindexed books below."))
            else:
                for k_i, (item, h) in enumerate(global_hits[:12]):
                    with st.container(border=True):
                        st.markdown(f"**{item['title']}** ({_cat_label(item['category'])}) › **{h['chapter']}** · Page {h['page']}")
                        st.caption(h["snippet"])
                        st.button(
                            trf("📖 Open & Jump to Page {0}", h["page"]),
                            key=f"g_jmp_{item['id']}_{k_i}_{h['page']}",
                            on_click=_jump_to_material_page,
                            args=(item["id"], h["page"], h["chapter"], lang()),
                        )

    if not shown:
        st.warning(tr("Nothing matches your filters."))
        return

    show_df(pd.DataFrame([{
        "Title": m["title"], "Folder": _cat_label(m["category"]), "Subject / Paper": m.get("subject", ""),
        "Semester": _sem_label(m["semester"]), "Size": _fmt_size(m["size"]), "Uploaded": m["uploaded_at"][:10],
    } for m in shown]))

    by_id = {m["id"]: m for m in shown}
    # Ensure programmatic jump (e.g. from Search All Folders or Library) stays valid in selectbox
    sel_key = f"mat_choice_{lang()}"
    if ss.get(sel_key) not in by_id:
        ss[sel_key] = next(iter(by_id))
    mid = st.selectbox(tr("Choose a material to download"), list(by_id), key=sel_key,
                       format_func=lambda i: f"{by_id[i]['title']}  ·  {_cat_label(by_id[i]['category'])}")
    m = by_id[mid]
    st.markdown("### " + m["title"])
    st.caption(trf("📁 {0} › {1}", store.dept, _cat_label(m["category"])))
    if m.get("subject"):
        st.markdown(trf("**Subject / Paper:** {0}", m["subject"]))
    if m.get("description"):
        st.info(m["description"])
    st.caption(trf("Uploaded by {0} on {1} · {2}", m.get("uploaded_by", "-"), m["uploaded_at"],
                   tr("External link") if m.get("external_url") or m.get("storage") == "external" else _fmt_size(m["size"])))

    data = None
    if m.get("external_url") or m.get("storage") == "external":
        ext_url = m.get("external_url") or "#"
        is_video = m.get("category") == "videos" or any(
            h in ext_url.lower() for h in ("youtube.com", "youtu.be", "vimeo.com")
        )
        if is_video:
            st.info(tr("This item is an external video link (such as YouTube)."))
            if "youtube.com" in ext_url.lower() or "youtu.be" in ext_url.lower():
                try:
                    st.video(ext_url)
                except Exception:
                    pass
            st.link_button(tr("🎬 Watch Video"), ext_url, **STRETCH)
        else:
            st.info(tr("This item is stored on Google Drive (or another external site). Nothing large is kept in the college portal database."))
            st.link_button(tr("Open on Google Drive / external site"), ext_url, **STRETCH)
    else:
        data = _material_bytes(store.dept, mid, m["uploaded_at"])
        if data is None:
            st.warning(tr("File is missing in storage."))
        else:
            with st.expander(tr("🔍 Preview Material"), expanded=True):
                _preview(store, m, mid, data)
        st.download_button(trf("⬇️ Download {0}", m["filename"]), data, file_name=m["filename"],
                           key=f"dlm_file_{mid}_{m.get('path', '')}", **STRETCH)

    idx_doc = _ensure_index_ui(store, m, mid, data)
    if idx_doc:
        _render_study_assistant(store, m, mid, idx_doc)


# ------------------------------------------------------------------ teachers / admin: upload + manage
def render_materials_manager(store, user):
    banner(tr("📤 Upload Study Materials"),
           trf("Department of {0} — add syllabus, notes and other materials to this department's folders", store.dept))
    if "mat_ok" in ss:
        n, cat = ss.pop("mat_ok")
        st.success(trf("Uploaded {0} file(s) to the “{1}” folder.", n, _cat_label(cat)))
    if "mat_msg" in ss:
        st.success(tr(ss.pop("mat_msg")))
    t_up, t_video, t_link, t_manage = st.tabs([
        tr("File upload (uses Supabase space — keep small)"),
        tr("🎬 Video link (YouTube)"),
        tr("🔗 Google Drive / external link"),
        tr("🗂️ Manage uploaded files"),
    ])
    st.caption(tr("Link materials use almost no Supabase storage. Prefer Drive links for books, large PYQs and scanned registers."))

    with t_up:
        st.caption(trf("Files are saved only in the {0} department's own folders — other departments never see them.", store.dept))
        ver = ss.setdefault("mat_ver", 0)
        with st.form(f"mat_upload_{ver}"):
            cat = st.selectbox(tr("Folder (category)"), list(MATERIAL_CATEGORIES),
                               format_func=lambda c: "📁 " + _cat_label(c), key="mat_up_cat")
            title = st.text_input(tr("Title (optional if you upload several files)"), key="mat_up_title")
            c1, c2 = st.columns(2)
            subject = c1.text_input(tr("Subject / Paper (optional)"), placeholder=tr("e.g. Mechanics · PHYS-101"), key="mat_up_subj")
            sem = c2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_up_sem")
            desc = st.text_area(tr("Description (optional)"), key="mat_up_desc")
            files = st.file_uploader(tr("Choose file(s) to upload"), type=MATERIAL_EXTS, accept_multiple_files=True)
            go = st.form_submit_button(tr("⬆️ Upload"), **STRETCH)
        st.caption(trf("Allowed: PDF, Word, PowerPoint, Excel, text, images, ZIP · max {0} MB per file", MAX_MATERIAL_MB))
        if go:
            if not files:
                st.error(tr("Please choose at least one file."))
            else:
                done = 0
                for f in files:
                    ext = Path(f.name).suffix.lower().lstrip(".")
                    if ext not in MATERIAL_EXTS:
                        st.error(trf("'{0}': file type not allowed.", f.name))
                    elif f.size > MAX_MATERIAL_MB * 1024 * 1024:
                        st.error(trf("'{0}' is larger than {1} MB and was skipped.", f.name, MAX_MATERIAL_MB))
                    else:
                        stem = Path(f.name).stem
                        name = (title.strip() if title.strip() and len(files) == 1
                                else f"{title.strip()} – {stem}" if title.strip() else stem)
                        raw_bytes = f.getvalue()
                        mid = store.add_material({"title": name, "category": cat, "subject": subject.strip(),
                                                  "semester": sem, "description": desc.strip(),
                                                  "uploaded_by": user["username"]}, f.name, raw_bytes)
                        try:
                            idx_doc = _build_material_index(raw_bytes, f.name, name)
                            if idx_doc:
                                store.save_material_index(mid, idx_doc)
                        except Exception:
                            pass
                        done += 1
                if done:
                    ss["mat_ok"] = (done, cat)
                    ss["mat_ver"] = ver + 1
                    st.rerun()

    with t_video:
        st.markdown(tr("Add video link (YouTube / external)"))
        st.caption(tr("Paste a YouTube or video link. Only the link is saved in the portal (uses no storage space)."))
        with st.form("mat_video_form"):
            v_title = st.text_input(tr("Title"), key="mat_vid_title")
            vc1, vc2 = st.columns(2)
            v_subject = vc1.text_input(tr("Subject / Paper (optional)"), key="mat_vid_subj")
            v_sem = vc2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_vid_sem")
            v_desc = st.text_area(tr("Description (optional)"), key="mat_vid_desc")
            v_url = st.text_input(tr("YouTube / video link"),
                                  placeholder="https://www.youtube.com/watch?v=... or https://youtu.be/...",
                                  key="mat_vid_url")
            go_vid = st.form_submit_button(tr("Add video link"), type="primary", **STRETCH)
        if go_vid:
            v_url = (v_url or "").strip()
            if not v_title.strip():
                st.error(tr("Title") + " — required")
            elif not (v_url.startswith("http://") or v_url.startswith("https://")):
                st.error(tr("Please paste a valid http(s) link."))
            else:
                mid = store.add_material_link(
                    {
                        "title": v_title.strip(),
                        "category": "videos",
                        "subject": (v_subject or "").strip(),
                        "semester": v_sem,
                        "description": (v_desc or "").strip(),
                        "uploaded_by": user.get("username", ""),
                    },
                    v_url,
                    user_name=user.get("username", ""),
                )
                audit("material_video_added", user["username"], f"{store.dept}/{mid}")
                ss["mat_msg"] = "Video link saved in the “Videos” folder."
                st.rerun()

    with t_link:
        st.markdown(tr("Add material by Google Drive link"))
        st.caption(tr("Paste a shareable Google Drive (or any) link. The file stays on Drive — only the link is stored here (saves Supabase space)."))
        with st.form("mat_link_form"):
            cat = st.selectbox(tr("Folder (category)"), list(MATERIAL_CATEGORIES),
                               format_func=lambda c: "📁 " + _cat_label(c), key="mat_link_cat")
            title = st.text_input(tr("Title"), key="mat_link_title")
            c1, c2 = st.columns(2)
            subject = c1.text_input(tr("Subject / Paper (optional)"), key="mat_link_subj")
            sem = c2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_link_sem")
            desc = st.text_area(tr("Description (optional)"), key="mat_link_desc")
            url = st.text_input(tr("Shareable link (Google Drive, OneDrive, etc.)"),
                                placeholder=tr("https://drive.google.com/file/d/..."), key="mat_link_url")
            outline = st.text_area(
                tr("Chapter / Topic Outline (optional — helps students search Drive books)"),
                placeholder=tr("One per line, e.g. Ch 1 (pp. 1-24): Electrostatics, Gauss Law"),
                height=100,
                key="mat_link_outline",
            )
            auto_idx = st.checkbox(
                trf("Try auto-indexing public Drive/web file (under {0} MB)", MAX_MATERIAL_MB),
                value=True,
                key="mat_link_autoidx",
            )
            go_link = st.form_submit_button(tr("Add link"), type="primary", **STRETCH)
        if go_link:
            url = (url or "").strip()
            if not title.strip():
                st.error(tr("Title") + " — required")
            elif not (url.startswith("http://") or url.startswith("https://")):
                st.error(tr("Please paste a valid http(s) link."))
            else:
                mid = store.add_material_link(
                    {
                        "title": title.strip(),
                        "category": cat,
                        "subject": (subject or "").strip(),
                        "semester": sem,
                        "description": (desc or "").strip(),
                        "uploaded_by": user.get("username", ""),
                    },
                    url,
                    user_name=user.get("username", ""),
                )
                idx_doc = None
                if auto_idx:
                    raw_bytes, ext = _try_fetch_external_material(url)
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, f"{title.strip()}.{ext}", title.strip())
                if idx_doc is None and outline.strip():
                    idx_doc = _parse_manual_toc_index(outline, title.strip())
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                audit("material_link_added", user["username"], f"{store.dept}/{mid}")
                ss["mat_msg"] = "Link saved. Students will open it on Google Drive."
                st.rerun()

    with t_manage:
        mats = store.materials()
        if not mats:
            st.info(tr("No materials uploaded yet."))
            return
        indexes = store.all_material_indexes()
        st.metric(tr("Files in this department"), len(mats))
        show_df(pd.DataFrame([{
            "ID": m["id"], "Title": m["title"], "Folder": _cat_label(m["category"]),
            "Semester": _sem_label(m["semester"]), "Size": _fmt_size(m["size"]),
            "Indexed": (f"{indexes[m['id']]['total_pages']}p / {len(indexes[m['id']]['chapters'])}ch"
                        if m["id"] in indexes else "No"),
            "Uploaded": m["uploaded_at"][:10],
        } for m in mats]))
        by_id = {m["id"]: m for m in mats}
        mid = st.selectbox(tr("Select material"), list(by_id), key="mat_edit_sel",
                           format_func=lambda i: f"{i} · {by_id[i]['title']}")
        m = by_id[mid]
        st.caption(tr("To move a file to another folder, delete it and upload it again."))
        with st.form(f"mat_edit_{mid}"):
            e_title = st.text_input(tr("Title"), value=m["title"])
            e_subject = st.text_input(tr("Subject / Paper (optional)"), value=m.get("subject", ""))
            e_sem = st.selectbox(tr("Semester"), SEMESTERS, index=SEMESTERS.index(m["semester"]),
                                 format_func=_sem_label)
            e_desc = st.text_area(tr("Description (optional)"), value=m.get("description", ""))
            a, b = st.columns(2)
            save = a.form_submit_button(tr("💾 Save changes"), **STRETCH)
            confirm = b.checkbox(tr("Confirm deletion"))
            delete = b.form_submit_button(tr("🗑️ Delete"), **STRETCH)
        if save:
            if not e_title.strip():
                st.error(tr("Title cannot be empty."))
            else:
                store.update_material(mid, {"title": e_title.strip(), "subject": e_subject.strip(),
                                            "semester": e_sem, "description": e_desc.strip()})
                ss["mat_msg"] = "Updated."
                st.rerun()
        if delete:
            if confirm:
                store.delete_material(mid)
                ss["mat_msg"] = "Deleted."
                st.rerun()
            else:
                st.warning(tr("Tick **Confirm deletion** first."))

        with st.expander("📇 Search Index & AI Study Guide Cache", expanded=False):
            c_idx1, c_idx2 = st.columns(2)
            if c_idx1.button("🔄 Rebuild Search Index", key=f"reidx_{mid}", **STRETCH):
                idx_doc = None
                if m.get("external_url") or m.get("storage") == "external":
                    raw_bytes, ext = _try_fetch_external_material(m.get("external_url") or "")
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, f"{m['title']}.{ext}", m["title"])
                else:
                    raw_bytes = store.read_material(mid)
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, m.get("filename") or "", m["title"])
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                    st.success(f"Indexed {idx_doc['total_pages']} page(s) and {len(idx_doc['chapters'])} chapter(s).")
                    st.rerun()
                else:
                    st.warning("Automatic text extraction returned nothing. Paste a chapter outline below instead.")
            if c_idx2.button("🧹 Clear Cached AI Study Guides", key=f"clrgd_{mid}", **STRETCH):
                store.delete_material_guides(mid)
                st.success("Cleared cached AI guides for this material.")
            manual_outline = st.text_area(
                tr("Chapter / Topic Outline (optional — helps students search Drive books)"),
                placeholder=tr("One per line, e.g. Ch 1 (pp. 1-24): Electrostatics, Gauss Law"),
                key=f"man_out_{mid}",
            )
            if st.button("💾 Save Manual Chapter Outline", key=f"sav_out_{mid}"):
                idx_doc = _parse_manual_toc_index(manual_outline, m["title"])
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                    st.success(f"Saved {len(idx_doc['chapters'])} chapter(s) to search index.")
                    st.rerun()
                else:
                    st.warning("Enter at least one chapter line.")


# ======================================================================
# VIEWS/TESTS — Teacher: create and manage tests - question selection, opening/closing time, time limit, shuffling.
# ======================================================================
STATUS_LABELS = {"draft": "Draft", "scheduled": "Scheduled", "open": "Open", "closed": "Closed"}


def _status(t):
    return "draft" if not t.get("published") else test_status(t, now())


def _editor(store, prefix, test=None):
    """Draws the test form. Returns the data dict when the teacher presses Save, else None."""
    qs = store.questions()
    if not qs:
        st.warning(tr("Add questions in the Question Creator first — a test is made from the question bank."))
        return None
    by_id = {q["id"]: q for q in qs}
    t = test or {}
    k = lambda n: f"{prefix}_{n}"
    st.caption(trf("All dates and times are in {0}.", TIMEZONE))
    title = st.text_input(tr("Test title"), value=t.get("title", ""), placeholder=tr("e.g. Internal Assessment 1"), key=k("title"))
    instr = st.text_area(tr("Instructions for students (optional)"), value=t.get("instructions", ""), key=k("instr"))
    default = [i for i in t.get("question_ids", list(by_id)) if i in by_id]
    chosen = st.multiselect(tr("Questions in this test"), list(by_id), default=default, key=k("qs"),
                            format_func=lambda i: f"Q{by_id[i]['number']} · {by_id[i]['question'][:60]} ({by_id[i]['max_marks']:.1f})")
    st.caption(trf("Total marks: {0:.1f}", sum(by_id[i]["max_marks"] for i in chosen)))

    o, c = parse_dt(t.get("open_at")), parse_dt(t.get("close_at"))
    c1, c2 = st.columns(2)
    use_open = c1.checkbox(tr("Set an opening time"), value=bool(o), key=k("use_open"))
    open_at = ""
    if use_open:
        base = o or now().replace(second=0, microsecond=0)
        od = c1.date_input(tr("Opens on"), value=base.date(), key=k("od"))
        ot = c1.time_input(tr("Opening time"), value=base.time(), key=k("ot"))
        open_at = f"{od} {ot.strftime('%H:%M')}:00"
    use_close = c2.checkbox(tr("Set a closing time"), value=bool(c), key=k("use_close"))
    close_at = ""
    if use_close:
        base = c or (now() + timedelta(days=1)).replace(second=0, microsecond=0)
        cd = c2.date_input(tr("Closes on"), value=base.date(), key=k("cd"))
        ct = c2.time_input(tr("Closing time"), value=base.time(), key=k("ct"))
        close_at = f"{cd} {ct.strftime('%H:%M')}:00"

    dur = st.number_input(tr("Time limit in minutes (0 = no time limit)"), min_value=0, max_value=600, step=5,
                          value=int(t.get("duration_min") or 0), key=k("dur"))
    s1, s2 = st.columns(2)
    shuf_q = s1.checkbox(tr("Shuffle the order of questions"), value=bool(t.get("shuffle_questions")), key=k("sq"))
    shuf_o = s2.checkbox(tr("Shuffle the options of MCQs"), value=bool(t.get("shuffle_options")), key=k("so"))
    published = st.checkbox(tr("Publish (visible to students)"), value=t.get("published", True), key=k("pub"))
    if dur and not store.has_roster():
        st.warning(tr("There is no student roster yet, so a student could restart the timer by refreshing the page. "
                      "Import a class list (👥 Students) to enforce the time limit."))
    if st.button(tr("💾 Save test"), type="primary", key=k("save"), **STRETCH):
        if not title.strip():
            st.error(tr("Please give the test a title."))
        elif not chosen:
            st.error(tr("Select at least one question."))
        elif open_at and close_at and parse_dt(close_at) <= parse_dt(open_at):
            st.error(tr("The closing time must be after the opening time."))
        else:
            return {"title": title.strip(), "instructions": instr.strip(),
                    "question_ids": sorted(chosen, key=lambda i: natural_key(by_id[i]["number"])),
                    "open_at": open_at, "close_at": close_at, "duration_min": int(dur),
                    "shuffle_questions": shuf_q, "shuffle_options": shuf_o, "published": published}
    return None


def render_tests_manager(store, user):
    banner(tr("🧪 Tests"), trf("Department of {0} — schedule tests, set time limits and choose their questions", store.dept))
    if "test_msg" in ss:
        st.success(tr(ss.pop("test_msg")))
    t_new, t_manage = st.tabs([tr("➕ Create test"), tr("📋 Manage tests")])

    with t_new:
        ver = ss.setdefault("test_ver", 0)
        data = _editor(store, f"newt{ver}")
        if data:
            store.add_test({**data, "created_by": user["username"]})
            ss["test_msg"] = "Test saved."
            ss["test_ver"] = ver + 1
            st.rerun()

    with t_manage:
        tests = store.tests()
        if not tests:
            st.info(tr("No tests yet. Create one in the first tab — until then students see one general test with all questions."))
            return
        counts = {}
        for s in store.submissions():
            counts[s.get("test_id")] = counts.get(s.get("test_id"), 0) + 1
        by_q = {q["id"]: q for q in store.questions()}
        show_df(pd.DataFrame([{
            "ID": t["id"], "Title": t["title"], "Status": tr(STATUS_LABELS[_status(t)]),
            "Opens": (t.get("open_at") or "—")[:16], "Closes": (t.get("close_at") or "—")[:16],
            "Minutes": str(t.get("duration_min") or "—"), "Questions": len(t["question_ids"]),
            "Marks": sum(by_q[i]["max_marks"] for i in t["question_ids"] if i in by_q),
            "Submissions": counts.get(t["id"], 0),
        } for t in tests]))
        by_id = {t["id"]: t for t in tests}
        tid = st.selectbox(tr("Select test"), list(by_id), key="test_sel", format_func=lambda i: f"{i} · {by_id[i]['title']}")
        t = by_id[tid]
        data = _editor(store, f"edit_{tid}", t)
        if data:
            store.update_test(tid, data)
            ss["test_msg"] = "Test updated."
            st.rerun()
        st.markdown("---")
        ok = st.checkbox(tr("Confirm deletion"), key=f"deltest_ok_{tid}")
        if st.button(tr("🗑️ Delete test"), key=f"deltest_{tid}", **STRETCH):
            if ok:
                store.delete_test(tid)
                ss["test_msg"] = "Test deleted."
                st.rerun()
            else:
                st.warning(tr("Tick **Confirm deletion** first."))
        st.caption(tr("Deleting a test does not delete the answers students already submitted."))


# ======================================================================
# VIEWS/ROSTER — Teacher: class roster. Importing it switches the department to roll-number + PIN student login.
# ======================================================================
_TEMPLATE = "roll,name,semester\n101,Rahul Sharma,1\n102,Ananya Das,1\n"
_ROLL = ("roll", "roll no", "roll no.", "roll number", "rollno", "id", "student id", "reg no", "registration no")
_NAME = ("name", "student name", "student", "full name")
_SEM = ("semester", "sem", "section", "class")


def _parse(text):
    """CSV / tab / semicolon text -> [{roll, name, semester}]. Header row optional."""
    text = text.lstrip("\ufeff").strip()
    if not text:
        return []
    first = text.splitlines()[0]
    delim = max(",\t;", key=first.count) if any(d in first for d in ",\t;") else ","
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    ri, ni, si, start = 0, 1, 2, 0
    head = [c.lower() for c in rows[0]]
    if any(h in _ROLL for h in head) and any(h in _NAME for h in head):
        ri = next(i for i, h in enumerate(head) if h in _ROLL)
        ni = next(i for i, h in enumerate(head) if h in _NAME)
        si = next((i for i, h in enumerate(head) if h in _SEM), None)
        start = 1
    out = []
    for r in rows[start:]:
        if len(r) > max(ri, ni):
            out.append({"roll": r[ri], "name": r[ni], "semester": r[si] if si is not None and len(r) > si else ""})
    return out


def _show_credentials():
    creds = ss.get("roster_creds")
    if not creds:
        return
    st.warning(tr("🔑 Write down or download these PINs NOW. They are stored only in scrambled form and cannot be shown again "
                  "(you can always generate a new PIN for a student)."))
    df = pd.DataFrame(creds).rename(columns={"roll": "Roll", "name": "Name", "pin": "PIN"})
    show_df(df)
    st.download_button(tr("📥 Download PIN sheet (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                       file_name="student_pins.csv", mime="text/csv", **STRETCH)
    if st.button(tr("✅ I have saved the PINs — clear them from the screen"), **STRETCH):
        ss.pop("roster_creds", None)
        st.rerun()


def render_roster_manager(store, user):
    banner(tr("👥 Student Roster & Logins"), trf("Department of {0} — class list with roll numbers and private PINs", store.dept))
    roster = store.roster()
    if roster:
        st.success(trf("Student login is ON: {0} student(s) on the roster. Only they can take tests here.", len(roster)))
    else:
        st.info(tr("No roster yet — students type their own name and roll number. Import a class list to switch on "
                   "roll-number + PIN login (this also enforces one attempt per student and test time limits)."))
    _show_credentials()
    t_import, t_list = st.tabs([tr("📥 Import class list"), tr("👥 Students")])

    with t_import:
        st.caption(tr("Columns: roll, name, and optionally semester. A header row is recommended."))
        st.download_button(tr("📄 Download CSV template"), _TEMPLATE.encode("utf-8"), file_name="roster_template.csv",
                           mime="text/csv", **STRETCH)
        up = st.file_uploader(tr("Upload class list (CSV)"), type=["csv", "txt"], key="roster_file")
        pasted = st.text_area(tr("…or paste it here (one student per line: roll, name, semester)"), key="roster_paste", height=120)
        reset = st.checkbox(tr("Also generate new PINs for students who are already on the roster"), key="roster_reset")
        if st.button(tr("📥 Import students"), type="primary", **STRETCH):
            text = up.getvalue().decode("utf-8-sig", errors="replace") if up is not None else pasted
            rows = _parse(text)
            if not rows:
                st.error(tr("No students found. Check the columns and try again."))
            else:
                with st.spinner(tr("Creating logins…")):
                    creds, updated = store.import_students(rows, reset_existing=reset)
                ss["roster_creds"] = creds
                st.success(trf("Imported: {0} new, {1} updated.", len(creds), updated))
                st.rerun()

    with t_list:
        roster = store.roster()
        if not roster:
            st.info(tr("The roster is empty."))
        else:
            q = st.text_input(tr("Search roll or name"), key="roster_q").strip().lower()
            items = [(k, v) for k, v in sorted(roster.items()) if not q or q in k.lower() or q in v["name"].lower()]
            show_df(pd.DataFrame([{"Roll": v["roll"], "Name": v["name"], "Semester": v.get("semester", ""),
                                   "Added": v.get("created", "")[:10]} for _, v in items]))
            if items:
                by_key = dict(items)
                key = st.selectbox(tr("Select student"), list(by_key), key="roster_sel",
                                   format_func=lambda k: f"{by_key[k]['roll']} · {by_key[k]['name']}")
                c1, c2 = st.columns(2)
                if c1.button(tr("🔑 Generate new PIN"), **STRETCH):
                    pin = store.reset_student_pin(key)
                    ss["roster_creds"] = [{"roll": by_key[key]["roll"], "name": by_key[key]["name"], "pin": pin}]
                    st.rerun()
                ok = c2.checkbox(tr("Confirm deletion"), key=f"roster_del_ok_{key}")
                if c2.button(tr("🗑️ Remove student"), **STRETCH):
                    if ok:
                        store.delete_student(key)
                        st.rerun()
                    else:
                        st.warning(tr("Tick **Confirm deletion** first."))
        st.markdown("---")
        with st.form("roster_add_one", clear_on_submit=True):
            st.markdown(tr("#### ➕ Add one student"))
            a, b, c = st.columns([1, 2, 1])
            roll = a.text_input(tr("Roll Number"))
            name = b.text_input(tr("Student Name"))
            sem = c.selectbox(tr("Semester"), SEMESTERS, format_func=lambda s: tr("General") if s == "General" else trf("Semester {0}", s))
            add = st.form_submit_button(tr("Add student"), **STRETCH)
        if add:
            creds, _ = store.import_students([{"roll": roll, "name": name, "semester": "" if sem == "General" else sem}])
            if creds:
                ss["roster_creds"] = creds
                st.rerun()
            else:
                st.error(tr("Enter a roll number and a name (a student with this roll may already exist)."))
        if roster:
            st.markdown("---")
            st.caption(tr("Removing the whole roster switches this department back to anonymous mode (students type their own name and roll)."))
            ok = st.checkbox(tr("Confirm deletion"), key="roster_clear_ok")
            if st.button(tr("🗑️ Remove the whole roster"), **STRETCH):
                if ok:
                    store.clear_roster()
                    st.rerun()
                else:
                    st.warning(tr("Tick **Confirm deletion** first."))


# ======================================================================
# VIEWS/GUIDE — Help content: step-by-step guide (sidebar), FAQ page and the public reviews page.
# ======================================================================
GUIDE = {
    "student": [
        "Choose your language — English or বাংলা — at the top of this panel.",
        "On **Home**, select your department and press **Enter Student Portal**.",
        "Sign in with the roll number and PIN given by your teacher. If no class list exists yet, just type your name and roll number.",
        "Open **Take Assessment**, choose a test and press **Start test**. For timed tests the clock starts at once — do not refresh the page.",
        "Answer every question. Upload your handwritten pages or code file where asked, then press **Review My Answers**.",
        "Check your answers, edit anything you want, tick the confirmation box and press **Final Submit**. Save your Submission ID and PIN if they are shown.",
        "When your teacher finishes marking, open **My Report Card** to see your marks and download your report card.",
        "Open **Study Materials** any time to download your department's syllabus, notes and question papers.",
        "In **Study Materials**, use the filters and search box to find materials, then open **🔍 Preview Material** to read supported files without downloading them first.",
        "In the PDF preview, use **📸 Save page screenshot(s)** to select one or more pages and save them as PNG images. A single page downloads as a PNG; multiple pages are provided in a ZIP file.",
        "Use **🔎 Find a Chapter or Topic Inside Books & Materials** to search indexed books and notes by keyword and jump to a matching page.",
        "Open **✨ Summarise, Illustrate & Examples** on a material, choose a chapter or page range, and generate a summary, conceptual illustration and worked examples. You can download the study guide as a Markdown file.",
        "If a book is marked **Digital Copy** in the Department Library, use its chapter-search option to explore the linked digital material.",
        "Open **Department Library** to search your department's catalogue by title, author, accession number or ISBN. Use the category filter or **Available only** to narrow the list. Books marked **Digital Copy** can be searched chapter by chapter.",
        "Sign in with your roll number and PIN, then open **My Loans** in the library to see your borrowed books, due dates and fines. Books are issued and returned by faculty only.",
        "The **Scanned registers** tab in the library shows scanned copies of the department's old paper registers.",
        "Open **Feedback Survey** to rate your department's curriculum, teaching, evaluation and resources. It is anonymous: no name or roll number is stored.",
    ],
    "teacher": [
        "Select your department on **Home**, open **Faculty Login** and sign in with the username and temporary password from the administrator. Choose a new password when asked.",
        "**Question Creator:** add questions with a number, marks, type, question prompt and answer key. Marks can be entered in half-mark steps; the portal displays marks to one decimal place.",
        "For scanned or text-based question papers, use **📄 Smart PDF / Scanned Image Importer**. Upload a PDF, PNG or JPG and press **🚀 Process & Import Questions**.",
        "OCR is not always accurate, especially for mathematical expressions. Compare the extracted text with the original page images, correct the editable text, and write important equations in LaTeX before previewing and importing the detected questions.",
        "Use **Preview questions detected** to check the question and subquestion divisions before adding them to the question bank. Do not rely on OCR output without checking the original scan.",
        "In **Question Creator**, open **🔤 Bengali writing helper** to type Bengali in English letters or translate English text into Bengali, then add the result to your question.",
        "**Students:** import your class list (CSV) and download the PIN sheet — PINs are shown only once.",
        "**Tests:** create a test — choose its questions, opening and closing time, and time limit — and publish it.",
        "**Upload Materials:** put the syllabus, notes and question papers in your department's folders.",
        "In **Upload Materials**, use **🔗 Google Drive / external link** to add a book or large file by its shareable link — only the link is stored, which saves space. Add a chapter outline (one line per chapter) so students can search inside it.",
        "**Evaluation:** open each submission, give marks and remarks to written and code answers, then press **Finalise** to create the report card.",
        "**Analytics:** see averages, score distribution, weak questions and test comparison, and download the results as CSV.",
        "**Department Library → ⚙️ Library Settings:** set the loan period, books allowed per member, fine per day, renewal limit and accession number prefix once.",
        "**Department Library → ➕ Add / Accession:** add books one by one (leave the accession number blank to get the next one automatically) or import many from a CSV. You can link a book to its digital copy in Study Materials.",
        "**Department Library → 🔄 Issue & Return:** issue a book to a student (from the class list), faculty/staff or another member, then renew, return or mark it lost under **Active loans**.",
        "**💰 Fines** lists overdue loans and lets you record payments. **📄 Scanned registers** keeps scans or Drive links of old registers, and **📊 Library Reports** shows totals, most issued titles and a downloadable circulation log.",
        "In **Question Creator**, add **Course Outcome(s)** (for example CO1, CO2) to each question. **Analytics → CO Attainment** then shows how well each outcome was achieved.",
        "Use the **Feedback Survey → Results & Action Taken** page to review student feedback and record departmental action. Use **NAAC Evidence** for the academic-year summary and **Evidence Locker** to organise supporting documents by attribute and year.",
        "Open **Feedback Survey → Results & Action Taken** to see average ratings, read comments and record what the department did about the feedback.",
        "Open **NAAC Evidence** to download a ready summary (PDF and CSV tables) of assessments, CO attainment, study materials, library and feedback for an academic year.",
        "Open **Evidence Locker** to file minutes, circulars, reports, certificates and photographs for the year, tag each with the NAAC attribute it supports, and download a tagged ZIP for the IQAC.",
        "Sign out from **Account** when you finish, especially on a shared computer.",
    ],
    "admin": [
        "Open **Faculty Login** and sign in as `admin`; set a new permanent password.",
        "In **Admin Console → Faculty Accounts**, choose a department first, then create each teacher's username and temporary password.",
        "Use **Reset password** if a teacher forgets theirs, and **Delete account** when someone leaves.",
        "In **Storage & Backup**, press **Test connection** after any setup change and **Back up now** before big changes. Restore only when really needed.",
        "You can manage the library of any department: select it on **Home**, then open **Department Library**.",
        "To switch on AI study guides, add `GEMINI_API_KEY` (a free key from Google AI Studio) to Streamlit Secrets. Without it, students see only a basic extract.",
        "In **Storage & Backup**, connect a second file storage (Backblaze B2 or Cloudflare R2, 10 GB free each) so big files do not fill Supabase, and use **Show storage usage** to watch the limits.",
        "In **Storage & Backup**, connect Google Drive as an off-site copy: backups are copied there automatically, so a problem at Supabase or the second storage cannot lose them.",
        "Check the **Audit Log** now and then for failed sign-ins and other security events.",
        "Remove inappropriate entries from **Reviews**.",
    ],
}
ROLE_LABELS = {"student": "Student", "teacher": "Teacher", "admin": "Administrator"}


def sidebar_guide(user, dept):
    """Expandable step-by-step guide for the left panel; opens on the steps that match the signed-in role."""
    default = "admin" if user and user["role"] == "admin" else "teacher" if user else "student"
    with st.expander(tr("📖 How to use this portal — step by step")):
        who = st.selectbox(tr("I am a…"), list(ROLE_LABELS), index=list(ROLE_LABELS).index(default),
                           format_func=lambda r: tr(ROLE_LABELS[r]), key=f"guide_who_{lang()}_{default}")
        st.markdown("\n".join(f"{i}. {tr(step)}" for i, step in enumerate(GUIDE[who], 1)))
        st.caption(tr("More answers are in ❓ FAQ."))


FAQ = [
    ("🎓 Students", [
        ("I forgot my PIN. What should I do?",
         "Ask your teacher to open **Students**, select your name and press **Generate new PIN**. Your old PIN stops working."),
        ("What happens if I refresh the page during a test?",
         "Answers you have not submitted are lost, but the test clock keeps running. Sign in again and press **Resume test**. Avoid refreshing and keep your internet on."),
        ("What if the time ends while I am writing?",
         "Your answers are submitted automatically and marked as auto-submitted. If the page could not react immediately, the submission is also marked late and your teacher decides what to do."),
        ("Can I take a test twice?",
         "No — each test allows one attempt per student. If something went wrong, ask your teacher; they can remove your submission so you can try again."),
        ("Why can't I see the test I am looking for?",
         "A test appears only after the teacher publishes it. It can also be **not open yet** or **closed** — the dates are shown on the test card (Indian time)."),
        ("Where can I find my marks and report card?",
         "Under **My Report Card**, after your teacher has finalised the evaluation. Until then it shows that evaluation is pending."),
        ("My name is in Bengali. Which report card should I download?",
         "Use the **Printable report card (HTML)**: open it and choose Print → Save as PDF. It shows Bengali letters correctly; the plain PDF may not."),
        ("Which files can I upload with my answers?",
         "Handwritten answers: PDF, PNG or JPG. Code: .py or .txt files. Each file can be up to 10 MB. Uploaded code is only stored for your teacher — it is never run."),
        ("I cannot find my department's study materials.",
         "Select the right department on **Home** first. Materials are kept separately for each department; if the folder is empty, your teacher has not uploaded anything yet."),
        ("How does the departmental library work?",
         "Faculty add books (accession), issue them to students or staff, record returns and collect fines. Students can browse the catalogue and see their own loans after signing in with roll number and PIN."),
        ("Can students issue books themselves?",
         "No. Only department faculty can issue, renew, return or mark books lost. Students browse and view their loans."),
        ("How do I see the books I have borrowed and my fine?",
         "Sign in with your roll number and PIN, then open **Department Library → My Loans**. Each book shows its issue date, due date and the fine so far (charged per day after the due date)."),
        ("What does 'Digital Copy' mean in the library catalogue?",
         "The book also exists in **Study Materials**. Press **🔎 Search Chapters & Summarise** below the catalogue to look for a topic inside it."),
        ("What are the scanned registers in the library?",
         "Scans or photos of the department's old paper registers (accession, issue/return, fines, stock verification). Faculty upload them and everyone can view them; some are Google Drive links."),
        ("Is the feedback survey really anonymous?",
         "Yes. Only your ratings, the kind of respondent you chose, your optional programme or semester and your written comments are saved. No name, roll number or login is stored."),
        ("Can I fill the survey more than once?",
         "The portal cannot tell anonymous responses apart, so please submit it once per semester. Faculty can remove duplicate or test entries."),
        ("How do I find a topic inside a book or my notes?",
         "In **Study Materials**, open **🔎 Find a Chapter or Topic Inside Books & Materials**, type a keyword (for example Gauss law) and open a result. Only indexed materials are searched. If a file is not indexed yet, open it and press **📇 Index this material for chapter search**. Google Drive books can be searched only when a teacher has added a chapter outline or indexed them."),
        ("How do I get a summary and worked examples of a chapter?",
         "Open the material, go to **✨ Summarise, Illustrate & Examples**, choose a chapter or a page range and press **✨ Generate Summary, Illustration & Guide**. You can download the guide as a .md file. A guide that was made before opens instantly; for new ones please wait a few seconds between requests. If the AI key is not set up, only a basic extract is shown."),
        ("Can I save a page of a PDF as a picture?",
         "Yes. In the preview of a material, open **📸 Save page screenshot(s)**, choose one or more pages and save them. One page downloads as a PNG; multiple pages are packaged in a ZIP file."),
        ("Do I need to download a study material before reading it?",
         "No. Open **🔍 Preview Material** to view supported PDFs, images and other previewable files in the portal. If a file type cannot be previewed, use its download option."),
        ("Why can I not find a chapter in a book?",
         "Chapter search works on indexed materials. Ask your teacher to index the uploaded material or add a chapter outline to a Google Drive book. Search with a short topic or keyword."),
        ("Can I use the AI study guide for any chapter?",
         "Open a material and choose **✨ Summarise, Illustrate & Examples**. Select a chapter or page range and generate the guide. Availability and the level of AI assistance depend on the portal's AI configuration; without the AI key, a basic text extract may be shown."),
    ]),
    ("👨\u200d🏫 Teachers", [
        ("How do I import questions from a scanned question paper?",
         "Open **Question Creator → Smart PDF / Scanned Image Importer**, upload a text-based or scanned PDF, PNG or JPG, set the default marks and question type, and press **🚀 Process & Import Questions**. Review the extracted text and original page images, correct errors, then use **Preview questions detected** before importing."),
        ("Why are mathematical symbols or equations incorrect after OCR?",
         "OCR may misread mathematical notation, especially in scanned or low-quality papers. The original uploaded page image is the authoritative reference. Correct the extracted text before importing and write important expressions in LaTeX, for example `\\(\\sin^2 x\\)`, `\\(\\frac{x^3}{3!}\\)` or `$$\\frac{dy}{dx}=x^2$$`. Always verify equations against the scan."),
        ("Can I edit the questions detected by the importer?",
         "Yes. Correct the editable extracted question-paper text, then press **Preview questions detected** to inspect the question and subquestion divisions. Make corrections before importing them into the question bank."),
        ("Why are marks displayed with one decimal place?",
         "The portal displays marks to one decimal place (for example 1.0, 1.5 or 2.0) for clarity. This is a display format; it does not change the stored marks or assessment calculations."),
        ("I forgot my password.",
         "Ask the administrator to reset it in **Admin Console → Faculty Accounts**. You will get a temporary password and must choose a new one at your next login."),
        ("How do I let a student retake a test?",
         "Open **Evaluation**, choose the student's submission and use **Delete submission** in the danger zone. The student's attempt is cleared too, so they can start again."),
        ("How do I switch student login on or off?",
         "Import a class list in **Students** to switch roll-number + PIN login on. Removing the whole roster switches back to anonymous mode, where students type their own name and roll."),
        ("Does the time limit work without a class list?",
         "Not reliably: without a class list the clock starts in the student's browser and a refresh can restart it. Import a class list to enforce time limits."),
        ("What happens to submissions if I edit or delete a question or test?",
         "Nothing — every submission keeps its own copy of the paper, so marks and report cards stay correct."),
        ("Can I upload large video lectures?",
         "Study materials accept PDF, Word, PowerPoint, Excel, text, images and ZIP up to 25 MB per file. For videos, upload a document that contains the link."),
        ("How do I add books to the library?",
         "Open **Department Library → ➕ Add / Accession**. Fill in the title and details; leave the accession number blank to get the next one automatically (based on the prefix in Library Settings). For many books, import a CSV with the columns accession_no (optional), title, author, publisher, year, isbn, category, copies, location."),
        ("How do I issue, renew or return a book?",
         "In **🔄 Issue & Return**, choose the book, the member type (student from the class list, faculty/staff or other) and the loan period, then press **Issue book**. Under **Active loans** you can renew, return or mark a book as lost."),
        ("How are library fines calculated?",
         "Fine = days overdue × the fine per day in **⚙️ Library Settings** (the default is ₹2 a day). Counting starts after the due date. Record payments in **💰 Fines**. A book marked lost is charged at least 30 days' fine."),
        ("How long can a book be kept, and how many can one person borrow?",
         "By default 14 days, up to 3 books per member and 1 renewal. Change these in **⚙️ Library Settings**."),
        ("How do I link a library book to its digital copy?",
         "Upload the book to **Study Materials** first. Then add or edit the book in **📚 Catalogue** and choose it under **Link to Digital Book / Study Material (optional)**. The catalogue then shows a Digital Copy and a chapter-search button."),
        ("Can I remove a book from circulation?",
         "Yes. In **📚 Catalogue**, select the book under **Edit book** and press **Withdraw book**. A withdrawn book cannot be issued; tick **Show withdrawn** to see it again."),
        ("Where do I keep scanned old registers, and should I upload or link them?",
         "Use **📄 Scanned registers**: upload a PDF, PNG or JPG (up to 25 MB) or paste a Google Drive link. A link stores almost nothing in Supabase, so prefer it for large files."),
        ("How do I add a Google Drive book to Study Materials?",
         "In **Upload Materials → 🔗 Google Drive / external link**, paste the shareable link and add a chapter outline, one per line, for example `Ch 1 (pp. 1-24): Electrostatics, Gauss Law`. Students can then search topics inside the book. Only the link is stored, so it uses almost no space."),
        ("How can I type Bengali questions without a Bengali keyboard?",
         "In **Question Creator**, open **🔤 Bengali writing helper**. Use **⌨️ Phonetic typing** to write Bengali words in English letters (put English words or formulas in {curly braces}), or **🌐 Translate English → Bengali**. Translation and the optional Google word suggestions send your text to Google over the internet."),
        ("How do I record Course Outcomes for a question?",
         "In **Question Creator**, type the outcome in **Course Outcome(s)**, for example `CO1` or `CO1, CO3`. You can edit it later. Older questions that have a tag such as CO3 in their Identifier are picked up automatically."),
        ("How is CO attainment calculated?",
         "A student meets the target for a CO when they score at least the target % (default 50) of the marks on all questions tagged with that CO. The CO level depends on the share of students who meet it: Level 3 at 70% or more, Level 2 at 60%, Level 1 at 50%. You can change all of these under **Analytics → CO Attainment**. Only finalised submissions are counted."),
        ("How do I save selected pages from an uploaded PDF?",
         "Open **Study Materials & Syllabus**, preview the PDF, then expand **📸 Save page screenshot(s)**. Select the required page or pages and download the PNG image or ZIP file."),
        ("What is the difference between NAAC Evidence and the Evidence Locker?",
         "**NAAC Evidence** compiles a year-wise summary from records already held in the portal and can be downloaded as a PDF or CSV ZIP. **Evidence Locker** is where faculty store supporting documents such as minutes, circulars, reports, certificates and photographs, tagged by attribute and academic year."),
        ("Where do I see the feedback results?",
         "Open **Feedback Survey** and choose **Results & Action Taken**. You see averages by area and by statement, written comments and a CSV download, and you can record the action taken."),
        ("What is on the NAAC Evidence page?",
         "A summary for one academic year (July to June): assessments and pass percentages, question bank and CO attainment, study materials, library holdings and circulation, and feedback with the action taken. Download it as a PDF or as CSV tables in a ZIP file. It contains no student names or roll numbers and does not calculate a NAAC score."),
        ("What is the Evidence Locker?",
         "A place for each department to file the documents behind its accreditation claims: minutes, circulars, event reports, certificates, photographs and data sheets. Tag each item with the NAAC attribute it supports and its academic year, then use **Coverage** to spot gaps and **Export** to download a tagged ZIP."),
        ("Who can see the Evidence Locker?",
         "Only the faculty of that department and the administrator. Students cannot open it."),
        ("Where are the locker files stored?",
         "The details are records in Supabase. The files use the same routing as other files, so big ones go to the second file storage (Backblaze B2 or Cloudflare R2) automatically."),
        ("Can the tags be changed?",
         "Yes. The administrator can edit the tag list at the bottom of the **Evidence Locker** page. The default list follows the draft NAAC attributes; change it when the final manual is published. Existing items keep their tags."),
    ]),
    ("🛡️ Administrators", [
        ("I forgot the admin password.",
         "Put a new value for `ADMIN_RESET_PASSWORD` in Streamlit Secrets, save, and sign in with it; then choose a new password."),
        ("Is the data safe? Where is it stored?",
         "Records and files are stored in your Supabase project. Passwords and PINs are stored in scrambled form, sign-ins are locked after repeated mistakes, and automatic backups are kept. Download a backup now and then for extra safety."),
        ("How do backups and restore work?",
         "A backup is made automatically when the app is used and the last one is over 24 hours old; the latest 15 are kept. Restoring replaces all records with the backup (after taking a safety copy) and needs you to type RESTORE."),
        ("Where are library records stored?",
         "In the same Supabase project as the rest of the portal, under each department. Backups include library data."),
        ("Can I manage the library of every department?",
         "Yes. Select the department on **Home** and open **Department Library**: administrators have the same rights there as the department's faculty."),
        ("How do I switch on AI summaries (study guides)?",
         "Get a free key from Google AI Studio and add it as `GEMINI_API_KEY` in Streamlit Secrets (`GEMINI_MODEL` is optional). A guide is saved after it is first made, and there is a short wait between new ones to protect the free quota. Without a key, students see a basic extract."),
        ("Where is the feedback survey data stored?",
         "In the same Supabase project as the rest of the portal, under each department. Backups include it."),
        ("Why connect Google Drive as well?",
         "As an off-site safety copy. Backups (and, if you choose, Evidence Locker files or every file) are copied to a folder in a Google Drive, so a problem at Supabase or the second storage cannot lose them. It is read only when a file is missing everywhere else."),
        ("Which Google account's space is used, and who can see the files?",
         "The account that signed in when the refresh token was created. The portal asks only for the drive.file permission, so it can see only the folder and files it created itself, never the rest of that Drive. Use an account the department controls, such as an official college account."),
        ("Why must the Google app be published, and what if the authorisation stops working?",
         "If the OAuth consent screen stays in 'Testing', Google ends the authorisation after 7 days; setting it to 'In production' for your own use avoids that. If it still stops, the portal keeps working on Supabase and the second storage, copies to Drive pause and the panel shows the error. Create a new refresh token with `get_drive_token.py` and replace the secret."),
        ("Why connect a second file storage?",
         "Supabase's free plan allows 1 GB of files and a 500 MB database. A second file storage (Backblaze B2 or Cloudflare R2, 10 GB free each) is a larger place for big files such as study materials, books and answer scans. Records always stay in Supabase; only files are routed."),
        ("Backblaze B2 or Cloudflare R2: which should we use?",
         "Both work with the portal. Backblaze B2 gives the first 10 GB free and its sign-up page says no credit card is required; downloads are free up to three times the data you store. Cloudflare R2 also gives 10 GB free with free downloads, but Cloudflare asks for a payment method when R2 is activated. If both are configured, Backblaze B2 is used."),
        ("How do I connect the second file storage?",
         "Create a private bucket and an application key limited to it. Add the secrets to Streamlit Secrets: `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET` and `B2_ENDPOINT` for Backblaze B2, or `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and `R2_BUCKET` for Cloudflare R2. Add `boto3` to requirements.txt, reboot the app and press **Test second storage** in **Admin Console → Storage & Backup**."),
        ("What happens to files uploaded before the second storage was connected?",
         "They keep working: the portal looks in Supabase first and then in the second storage. To free Supabase space use **Move existing large files to the second storage**, which copies each file, checks its size and only then removes the original. Make a backup first."),
        ("What if the second file storage cannot be reached?",
         "New uploads fall back to Supabase so nothing is lost, and backups fall back to the database. Files that already live in the second storage cannot be opened until it is reachable again."),
    ]),
]


def render_faq():
    banner(tr("❓ Frequently Asked Questions"), tr("Quick answers for students, teachers and administrators"))
    q = st.text_input(tr("Search the questions"), key=f"faq_q_{lang()}").strip().lower()
    shown = 0
    for title, items in FAQ:
        rows = [(tr(a), tr(b)) for a, b in items if not q or q in tr(a).lower() or q in tr(b).lower()]
        if not rows:
            continue
        st.markdown(f"#### {tr(title)}")
        for question, answer in rows:
            with st.expander(question):
                st.markdown(answer)
            shown += 1
    if not shown:
        st.info(tr("No question matches your search."))
    st.caption(tr("Still stuck? Please ask your department teacher, or write a review with your question."))


REVIEW_ROLES = {"student": "Student", "teacher": "Teacher", "other": "Parent / Other"}
REVIEW_COOLDOWN = 600
_MD_SPECIAL = re.compile(r"([\\`*_\[\]()#!|~$<>&])")


def _plain(text):
    """Make user text safe for markdown: no links, images, HTML or formatting - only plain text."""
    return _MD_SPECIAL.sub(r"\\\1", text).replace("\n", "  \n")


def render_reviews(user):
    banner(tr("⭐ Reviews & Feedback"), tr("Share your experience with the portal — your review helps us improve it"))
    try:
        reviews = list_reviews()
    except StorageError as e:
        st.error(str(e))
        return
    if reviews:
        total = len(reviews)
        avg = sum(r["rating"] for _, r in reviews) / total
        c1, c2 = st.columns(2)
        c1.metric(tr("Average rating"), f"{avg:.1f} / 5")
        c2.metric(tr("Total reviews"), total)
        for n in range(5, 0, -1):
            cnt = sum(1 for _, r in reviews if r["rating"] == n)
            a, b, c = st.columns([1, 6, 1])
            a.markdown(f"{n} ⭐")
            b.progress(cnt / total)
            c.markdown(str(cnt))
    else:
        st.info(tr("No reviews yet — be the first to write one!"))

    st.markdown(tr("#### ✍️ Write a review"))
    ver = ss.setdefault("rv_ver", 0)
    with st.form(f"review_form_{ver}"):
        a, b = st.columns(2)
        name = a.text_input(tr("Your name (optional)"), max_chars=60)
        role = b.selectbox(tr("I am a…"), list(REVIEW_ROLES), format_func=lambda r: tr(REVIEW_ROLES[r]), key=f"rv_role_{lang()}_{ver}")
        c, d = st.columns(2)
        dept_opts = [""] + DEPARTMENTS
        dept = c.selectbox(tr("Department (optional)"), dept_opts, key=f"rv_dept_{lang()}_{ver}",
                           format_func=lambda x: tr("Not specified") if not x else dname(x))
        rating = d.radio(tr("Your rating"), [5, 4, 3, 2, 1], horizontal=True, format_func=lambda n: "⭐" * n, key=f"rv_rating_{ver}")
        comment = st.text_area(tr("Your review"), max_chars=600, placeholder=tr("What worked well? What can be improved?"))
        send = st.form_submit_button(tr("📨 Submit review"), **STRETCH)
    st.caption(tr("Maximum 600 characters. Please be respectful — reviews are public."))
    if send:
        wait = REVIEW_COOLDOWN - (time.time() - ss.get("rv_last", 0))
        if len(comment.strip()) < 5:
            st.error(tr("Please write a short comment (at least 5 characters)."))
        elif wait > 0:
            st.error(tr("Please wait a few minutes before posting another review."))
        else:
            add_review(name, role, dept, rating, comment)
            ss["rv_last"] = time.time()
            ss["rv_ver"] = ver + 1
            ss["rv_thanks"] = True
            st.rerun()
    if ss.pop("rv_thanks", False):
        st.success(tr("Thank you! Your review has been added."))

    if reviews:
        st.markdown("---")
        shown = ss.setdefault("rv_shown", 10)
        admin_view = is_admin(user)
        for key, r in reviews[:shown]:
            who = r["name"] or tr("Anonymous")
            meta = " · ".join(x for x in [tr(REVIEW_ROLES.get(r["role"], "Parent / Other")), dname(r["dept"]) if r["dept"] else "", r["created"][:10]] if x)
            st.markdown(f"{'⭐' * r['rating']}  **{_plain(who)}**")
            st.caption(_plain(meta))
            st.markdown(_plain(r["comment"]))
            st.markdown("<hr style='margin:6px 0;opacity:.25'>", unsafe_allow_html=True)
            if admin_view and st.button(tr("🗑️ Delete review"), key=f"rvdel_{key}"):
                delete_review(key)
                st.success(tr("Review deleted."))
                st.rerun()
        if len(reviews) > shown and st.button(tr("Show more reviews"), **STRETCH):
            ss["rv_shown"] = shown + 10
            st.rerun()


# ======================================================================
# VIEWS/BENGALI — Bengali writing helper for teachers: phonetic typing (English letters -> Bengali script) and optional online translation.
# ======================================================================
CONSONANTS = {
    "k": "ক", "kh": "খ", "g": "গ", "gh": "ঘ", "Ng": "ঙ", "c": "চ", "ch": "ছ", "chh": "ছ", "j": "জ", "jh": "ঝ", "NG": "ঞ",
    "T": "ট", "Th": "ঠ", "D": "ড", "Dh": "ঢ", "N": "ণ", "t": "ত", "th": "থ", "d": "দ", "dh": "ধ", "n": "ন",
    "p": "প", "ph": "ফ", "f": "ফ", "b": "ব", "bh": "ভ", "v": "ভ", "m": "ম", "z": "য", "y": "য়", "r": "র", "l": "ল",
    "sh": "শ", "Sh": "ষ", "s": "স", "h": "হ", "R": "ড়", "Rh": "ঢ়",
    "q": "ক", "kSh": "ক্ষ", "kkh": "ক্ষ", "GY": "জ্ঞ", "x": "ক্স",
}
SIGNS = {"ng": "ং", ":": "ঃ", "^": "ঁ", "``": "ৎ"}
VOWELS = {
    "a": ("আ", "া"), "i": ("ই", "ি"), "I": ("ঈ", "ী"), "u": ("উ", "ু"), "U": ("ঊ", "ূ"),
    "rri": ("ঋ", "ৃ"), "e": ("এ", "ে"), "oi": ("ঐ", "ৈ"), "OI": ("ঐ", "ৈ"), "O": ("ও", "ো"),
    "ou": ("ঔ", "ৌ"), "OU": ("ঔ", "ৌ"), "o": ("অ", ""),
}
DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
_TOKENS = sorted(set(CONSONANTS) | set(SIGNS) | set(VOWELS), key=len, reverse=True)
_HASANTA = "্"


def to_bengali(text, digits=False, danda=True):
    """Phonetic Roman -> Bengali. Text inside {curly braces} is kept exactly as typed (for English words / formulas)."""
    out, i, n, after_consonant = [], 0, len(text), False
    while i < n:
        ch = text[i]
        if ch == "{":
            j = text.find("}", i + 1)
            if j == -1:
                j = n
            out.append(text[i + 1:j])
            after_consonant, i = False, j + 1
            continue
        tok = next((t for t in _TOKENS if text.startswith(t, i)), None)
        if tok is None and ch.isascii() and ch.isupper():
            text = text[:i] + ch.lower() + text[i + 1:]
            continue
        if tok is None:
            if danda and ch == "." and (i + 1 >= n or text[i + 1].isspace()) and not (out and out[-1][-1:].isdigit()):
                out.append("।")
            else:
                out.append(ch.translate(DIGITS) if digits else ch)
            after_consonant, i = False, i + 1
            continue
        i += len(tok)
        if tok in SIGNS:
            out.append(SIGNS[tok]); after_consonant = False
        elif tok in VOWELS:
            indep, sign = VOWELS[tok]
            out.append(sign if after_consonant else indep); after_consonant = False
        else:
            letter = CONSONANTS[tok]
            if after_consonant:
                out.append(_HASANTA)
                if tok == "y":
                    letter = "য"
            out.append(letter); after_consonant = True
    return "".join(out)


CHEAT_SHEET = """
| Type | Get | Type | Get | Type | Get |
|---|---|---|---|---|---|
| a | া / আ | i | ি / ই | I | ী / ঈ |
| u | ু / উ | U | ূ / ঊ | e | ে / এ |
| o | (silent) / অ | O | ো / ও | oi | ৈ / ঐ |
| ou | ৌ / ঔ | rri | ৃ / ঋ | ng | ং |
| k kh g gh | ক খ গ ঘ | Ng | ঙ | c ch (chh) j jh | চ ছ জ ঝ |
| T Th D Dh N | ট ঠ ড ঢ ণ | t th d dh n | ত থ দ ধ ন | p ph b bh m | প ফ ব ভ ম |
| z y r l | য য় র ল | sh Sh s h | শ ষ স হ | R Rh | ড় ঢ় |
| kSh / kkh | ক্ষ | GY | জ্ঞ | `` : ^ | ৎ ঃ ঁ |
"""
EXAMPLES = "ami bhalObasi → আমি ভালোবাসি · bangla → বাংলা · proshno → প্রশ্ন · bidyaloy → বিদ্যালয় · uttor → উত্তর · tOmar nam ki? → তোমার নাম কি?"


def parse_translation(payload):
    """Joins the sentence pieces of a Google-Translate style response."""
    return "".join(seg[0] for seg in payload[0] if seg and seg[0]).strip()


@st.cache_data(ttl=3600, max_entries=50, show_spinner=False)
def translate_en_bn(text):
    r = requests.get("https://translate.googleapis.com/translate_a/single",
                     params={"client": "gtx", "sl": "en", "tl": "bn", "dt": "t", "q": text[:2000]}, timeout=12)
    r.raise_for_status()
    return parse_translation(r.json())


GOOGLE_INPUT_URL = "https://inputtools.google.com/request"
GOOGLE_INPUT_ITC = "bn-t-i0-und"
BN_MAX_CHOOSER_WORDS = 200
_G_CACHE, _G_LOCK = {}, threading.Lock()
_WORD_TOKEN_RX = re.compile(r"\{[^}]*\}?|[A-Za-z][A-Za-z:^`]*|\s+|\d+|.", re.S)


def _google_fetch(word):
    with _G_LOCK:
        if word in _G_CACHE:
            return _G_CACHE[word]
    r = requests.get(GOOGLE_INPUT_URL, timeout=6, params={
        "text": word, "itc": GOOGLE_INPUT_ITC, "num": 6, "cp": 0, "cs": 1, "ie": "utf-8", "oe": "utf-8", "app": "demopage"})
    r.raise_for_status()
    data = r.json()
    result = tuple(c for c in data[1][0][1] if isinstance(c, str)) if data and data[0] == "SUCCESS" else ()
    with _G_LOCK:
        if len(_G_CACHE) > 5000:
            _G_CACHE.clear()
        _G_CACHE[word] = result
    return result


def google_suggest_many(words):
    def one(w):
        try:
            return w, _google_fetch(w)
        except Exception:
            return w, None
    found, failed = {}, False
    if words:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for w, res in ex.map(one, words):
                if res is None:
                    failed = True
                else:
                    found[w] = res
    return found, failed


def tokenize_for_chooser(text):
    toks = []
    for m in _WORD_TOKEN_RX.finditer(text):
        t = m.group(0)
        if t.startswith("{"):
            toks.append(("lit", t[1:-1] if t.endswith("}") else t[1:]))
        elif t[0].isascii() and t[0].isalpha():
            toks.append(("word", t))
        elif t.isspace():
            toks.append(("space", t))
        elif t.isdigit():
            toks.append(("num", t))
        else:
            toks.append(("punct", t))
    return toks


def word_candidates(word, google=()):
    options = []
    for c in list(google or ()) + [to_bengali(word, danda=False), word]:
        if c and c not in options:
            options.append(c)
    return options


def assemble_chosen(toks, picks, digits=False, danda=True):
    out = []
    for i, (kind, t) in enumerate(toks):
        if kind == "word":
            out.append(picks.get(i) or to_bengali(t, digits=digits, danda=False))
        elif kind == "num":
            out.append(t.translate(DIGITS) if digits else t)
        elif kind == "punct" and t == "." and danda \
                and (i + 1 >= len(toks) or toks[i + 1][0] == "space") \
                and not (i > 0 and toks[i - 1][1][-1:].isdigit()):
            out.append("।")
        else:
            out.append(t)
    return "".join(out)


def _forget_choices():
    ss.pop("bn_pref", None)
    for k in [k for k in ss.keys() if str(k).startswith("bnw_")]:
        del ss[k]


def word_chooser(src, digits=False, danda=True, use_google=True):
    toks = tokenize_for_chooser(src)
    words = [(i, t) for i, (k, t) in enumerate(toks) if k == "word"][:BN_MAX_CHOOSER_WORDS]
    google, failed = {}, False
    if use_google and words:
        lookups = sorted({t.lower() for _, t in words if re.fullmatch(r"[A-Za-z]+", t)})
        with st.spinner(tr("Fetching Bengali suggestions…")):
            google, failed = google_suggest_many(lookups)
    if failed:
        st.warning(tr("Google suggestions could not be reached - showing our own conversion and the typed word only."))
    if len([1 for k, _ in toks if k == "word"]) > len(words):
        st.info(trf("Only the first {0} words get a chooser; the rest use our own conversion.", BN_MAX_CHOOSER_WORDS))
    pref = ss.setdefault("bn_pref", {})
    picks = {}
    if words:
        st.markdown(tr("**Choose the Bengali word for each typed word** (the first option is selected by default):"))
    for row in range(0, len(words), 3):
        cols = st.columns(3)
        for col, (i, t) in zip(cols, words[row:row + 3]):
            opts = word_candidates(t, google.get(t.lower(), ()))
            idx = opts.index(pref[t]) if pref.get(t) in opts else 0
            with col:
                choice = st.selectbox(t, opts, index=idx, key=f"bnw_{i}_{t}")
            picks[i] = choice
            pref[t] = choice
    if words:
        st.button(tr("🧹 Forget remembered choices"), key="bn_forget", on_click=_forget_choices)
    return assemble_chosen(toks, picks, digits=digits, danda=danda)


def _insert(target_key, text):
    cur = ss.get(target_key, "") or ""
    ss[target_key] = (cur + (" " if cur and not cur.endswith((" ", "\n")) else "") + text).strip()
    ss["bn_added"] = True


def _use_buttons(prefix, text, targets):
    c1, c2 = st.columns([2, 1])
    key = c1.selectbox(tr("Put the Bengali text into"), list(targets), key=f"{prefix}_target_{lang()}_{'_'.join(targets)}",
                       format_func=lambda k: tr(targets[k]))
    c2.button(tr("➕ Add to this field"), key=f"{prefix}_add", on_click=_insert, args=(key, text), disabled=not text, **STRETCH)


def render_bengali_helper(targets):
    with st.expander(tr("🔤 Bengali writing helper — type in English letters, get Bengali")):
        if ss.pop("bn_added", False):
            st.success(tr("Added. Check the field in the form below."))
        t_type, t_tr = st.tabs([tr("⌨️ Phonetic typing"), tr("🌐 Translate English → Bengali")])
        with t_type:
            st.caption(tr("Type the Bengali words in English letters. Put English words or formulas in {curly braces} to keep them unchanged."))
            src = st.text_area(tr("Type here (English letters)"), key="bn_src", height=110,
                               placeholder="ami bhalObasi {Physics}. proshno 1: bidyut ki?")
            c1, c2 = st.columns(2)
            digits = c1.checkbox(tr("Write numbers in Bengali digits (০১২৩…)"), key="bn_digits")
            danda = c2.checkbox(tr("Turn a full stop into । "), value=True, key="bn_danda")
            use_google = st.checkbox(tr("Suggest Bengali words from Google (the typed words are sent to Google over the internet)"),
                                     value=True, key="bn_use_google")
            result = word_chooser(src, digits=digits, danda=danda, use_google=use_google) if src.strip() else ""
            st.markdown(tr("**Bengali result** (press the copy icon, or use the button below):"))
            st.code(result or " ", language=None, wrap_lines=True)
            _use_buttons("bnp", result, targets)
            with st.expander(tr("📋 Typing guide")):
                st.markdown(CHEAT_SHEET)
                st.caption(EXAMPLES)
        with t_tr:
            st.caption(tr("Machine translation by Google Translate. The English text is sent over the internet. "
                          "Always read and correct the result before using it."))
            eng = st.text_area(tr("English text"), key="bn_eng", height=110)
            if st.button(tr("🌐 Translate"), key="bn_translate", **STRETCH):
                if not eng.strip():
                    st.error(tr("Please type some English text first."))
                else:
                    try:
                        ss["bn_translated"] = translate_en_bn(eng.strip())
                    except Exception:
                        ss.pop("bn_translated", None)
                        st.error(tr("The translation service could not be reached. Please use phonetic typing instead."))
            if ss.get("bn_translated"):
                st.code(ss["bn_translated"], language=None, wrap_lines=True)
                _use_buttons("bnt", ss["bn_translated"], targets)


def _bengali_helper_panel():
    ver = ss.setdefault("new_q_ver", 0)
    qtype = ss.get(f"ntype_{ver}_{lang()}", "mcq")
    targets = {f"nprompt_{ver}": "Question Prompt", f"nid_{ver}": "Identifier / Topic tag (optional)"}
    if qtype == "mcq":
        targets.update({f"oa_{ver}": "Option A", f"ob_{ver}": "Option B", f"oc_{ver}": "Option C", f"od_{ver}": "Option D"})
    else:
        targets[f"nans_{ver}"] = "Reference solution / marking rubric" if qtype == "code" else "Model answer / evaluation guidelines"
    render_bengali_helper(targets)


# ======================================================================
# VIEWS/CREATOR — Teacher question creator: numbering, identifiers, weightage, manager and OCR importer.
# ======================================================================
def _flash():
    if "form_success" in ss:
        st.success(tr(ss.pop("form_success")))


def _math_input_help():
    st.caption(
        "Mathematical notation is supported using LaTeX. Examples: "
        r"`$x^2$`, `$\frac{a}{b}$`, `$\sqrt{x}$`, `$\int_0^1 f(x)\,dx$`, "
        r"`$\alpha+\beta$`. Use `$$ ... $$` for a centred display equation. "
        "The same notation is rendered for students and in question previews."
    )


def _math_preview(label, value, key):
    if value and value.strip():
        with st.expander(label, expanded=False):
            _render_question_markdown(value)


def _add_section(store):
    st.markdown(tr("#### ➕ Add New Question"))
    ver = ss.setdefault("new_q_ver", 0)
    k = lambda name: f"{name}_{ver}"

    qtype = st.selectbox(tr("Question Type"), list(QUESTION_TYPES), key=k("ntype") + "_" + lang(),
                         format_func=lambda c: tr(QUESTION_TYPES[c]))

    c1, c2, c3 = st.columns([1, 2, 1])
    number = c1.text_input(tr("Question No."), value=store.free_number(), key=k("nnum"),
                           help=tr("Printed on the paper and report card, e.g. 1, 2a, Q3"))
    identifier = c2.text_input(tr("Identifier / Topic tag (optional)"), placeholder=tr("e.g. Unit 2 – Kinematics · CO3"), key=k("nid"))
    marks = c3.number_input(tr("Max Marks"), min_value=0.5, max_value=100.0, step=0.5,
                            value=DEFAULT_MARKS[qtype], key=k(f"nmarks_{qtype}"), format="%.1f")

    co = st.text_input(tr("Course Outcome(s) (optional)"), placeholder=tr("e.g. CO1, CO2"), key=k("nco"),
                       help=tr("Used for CO-attainment reports and NAAC evidence. Separate several outcomes with commas."))
    _math_input_help()
    prompt = st.text_area(tr("Question Prompt"), placeholder=tr("Enter question text…"), key=k("nprompt"),
                          height=160, help="Enter ordinary text and LaTeX math in the same field.")
    math_expr = st.text_area(
        "Mathematical expression / equation (LaTeX)",
        placeholder=r"Examples: \frac{a}{b}    x^2+y^2=z^2    \int_0^1 f(x)\,dx",
        key=k("nmath"), height=90,
        help="Enter LaTeX here; it will be added as a display equation below the question text."
    )
    combined_prompt = prompt.strip()
    if math_expr.strip():
        expr = math_expr.strip()
        if not (expr.startswith("$$") or expr.startswith(r"\[") or expr.startswith(r"\(") or expr.startswith("$")):
            expr = "$$\n" + expr + "\n$$"
        combined_prompt = (combined_prompt + "\n\n" + expr).strip()
    _math_preview("Preview question / mathematical notation", combined_prompt, k("nprompt"))
    options, answer = [], ""
    if qtype == "mcq":
        a, b = st.columns(2)
        raw = [a.text_input(tr("Option A"), key=k("oa")), b.text_input(tr("Option B"), key=k("ob")),
               a.text_input(tr("Option C"), key=k("oc")), b.text_input(tr("Option D"), key=k("od"))]
        options = [o.strip() for o in raw if o.strip()]
        for i, option in enumerate(options):
            _math_preview(f"Option {i + 1} preview", option, f"{k('optpreview')}_{i}")
        if options:
            answer = st.selectbox(tr("Correct Option"), options, key=k("ocorrect"))
        else:
            st.info(tr("💡 Type at least 2 options above to activate the correct-option selector."))
    elif qtype == "code":
        answer = st.text_area(tr("Reference solution / marking rubric"), key=k("nans"),
                              placeholder=tr("Expected logic, test cases, rubric…"))
    else:
        answer = st.text_area(tr("Model answer / evaluation guidelines"), key=k("nans"), height=120)

    if st.button(tr("💾 Save Question to Bank"), type="primary", **STRETCH):
        if not combined_prompt:
            st.error(tr("Question prompt cannot be empty."))
        elif not number.strip():
            st.error(tr("Please give the question a number / identifier."))
        elif store.number_exists(number):
            st.error(trf("Question number **{0}** is already used in this department.", number.strip()))
        elif qtype == "mcq" and len(options) < 2:
            st.error(tr("MCQs require at least 2 options."))
        else:
            store.add_question({
                "number": number.strip(), "identifier": identifier.strip(), "type": qtype,
                "question": combined_prompt, "options": options if qtype == "mcq" else [],
                "answer": answer.strip(), "max_marks": float(marks), "co": co.strip(),
            })
            ss["form_success"] = f"Saved Question {number.strip()} ({marks:g} marks)."
            ss["new_q_ver"] = ver + 1
            st.rerun()


def _bank_overview(store):
    qs = store.questions()
    st.markdown(tr("#### 📚 Question Bank"))
    if not qs:
        st.info(tr("No questions yet — add the first one above."))
        return qs
    c1, c2, c3 = st.columns(3)
    c1.metric(tr("Questions"), len(qs))
    c2.metric(tr("Total Marks"), f"{sum(q['max_marks'] for q in qs):.1f}")
    c3.metric(tr("MCQs"), sum(q["type"] == "mcq" for q in qs))
    df = pd.DataFrame([{
        "No.": q["number"], "Identifier": q["identifier"], "CO": ", ".join(co_tags(q)), "Type": q["type"].upper(),
        "Marks": q["max_marks"], "Question": q["question"][:90] + ("…" if len(q["question"]) > 90 else ""),
    } for q in qs])
    show_df(df)
    return qs


def _edit_section(store, qs):
    if not qs:
        return
    st.markdown(tr("#### ✏️ Modify or Remove a Question"))
    st.caption(tr("Edits never change submissions already made — each submission keeps its own copy of the paper."))
    labels = {f"Q{q['number']} · {q['question'][:50]}…": q["id"] for q in qs}
    sel = st.selectbox(tr("Select question"), list(labels), key="edit_sel")
    q = next(x for x in qs if x["id"] == labels[sel])
    with st.form(f"edit_form_{q['id']}"):
        c1, c2, c3 = st.columns([1, 2, 1])
        number = c1.text_input(tr("Question No."), value=q["number"])
        identifier = c2.text_input(tr("Identifier / Topic"), value=q["identifier"])
        marks = c3.number_input(tr("Max Marks"), min_value=0.5, max_value=100.0, step=0.5, value=float(q["max_marks"]), format="%.1f")
        co = st.text_input(tr("Course Outcome(s) (optional)"), value=q.get("co", ""))
        st.caption("LaTeX mathematics is supported: use `$x^2$`, `\\frac{a}{b}`, `\\sqrt{x}`, `\\int`, `\\alpha`, or `$$ ... $$` for display equations.")
        prompt = st.text_area(tr("Prompt"), value=q["question"], height=160)
        opts_text = None
        if q["type"] == "mcq":
            opts_text = st.text_area(tr("Options (one per line)"), value="\n".join(q["options"]))
        answer = st.text_area(tr("Correct option / model answer / rubric"), value=q["answer"])
        col_a, col_b = st.columns(2)
        upd = col_a.form_submit_button(tr("🔄 Update"), **STRETCH)
        confirm_del = col_b.checkbox(tr("Confirm deletion"))
        dele = col_b.form_submit_button(tr("🗑️ Delete"), **STRETCH)

    if upd:
        options = [o.strip() for o in opts_text.splitlines() if o.strip()] if opts_text is not None else q["options"]
        if not prompt.strip() or not number.strip():
            st.error(tr("Number and prompt are required."))
        elif store.number_exists(number, exclude_id=q["id"]):
            st.error(tr("That question number is already used."))
        elif q["type"] == "mcq" and (len(options) < 2 or answer.strip() not in options):
            st.error(tr("MCQ needs ≥2 options and the answer must exactly match one of them."))
        else:
            data = [dict(x) for x in store.raw_questions()]
            for x in data:
                if x["id"] == q["id"]:
                    x.update(number=number.strip(), identifier=identifier.strip(), max_marks=float(marks), co=co.strip(),
                             question=prompt.strip(), answer=answer.strip(), options=options)
            store.save_questions(data)
            ss["form_success"] = f"Updated Question {number.strip()}."
            st.rerun()
    if dele:
        if confirm_del:
            store.save_questions([x for x in store.raw_questions() if x["id"] != q["id"]])
            ss["form_success"] = f"Deleted Question {q['number']}."
            st.rerun()
        else:
            st.warning(tr("Tick **Confirm deletion** first."))


def _normalise_ocr_math(text):
    """Conservative OCR clean-up: retain text while repairing common OCR math glyphs."""
    replacements = {
        "\u2212": "-", "\u2013": "-", "\u2014": "-", "\u00d7": r"\times ",
        "\u00f7": r"\div ", "\u2264": r"\leq ", "\u2265": r"\geq ",
        "\u2260": r"\ne ", "\u03c0": r"\pi ", "\u03b1": r"\alpha ",
        "\u03b2": r"\beta ", "\u03b8": r"\theta ", "\u221e": r"\infty ",
        "\u221a": r"\sqrt", "\u222b": r"\int ", "\u2202": r"\partial ",
        "\u210f": r"\hbar ", "\u0127": r"\hbar ", "ℏ": r"\hbar ",
        "\u00b2": "^2", "\u00b3": "^3",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r"\b([A-Za-z])\s*([²³23])\b", lambda m: m.group(1) + "^" + ("2" if m.group(2) in "²2" else "3"), text)
    return text


def _pil_to_png_bytes(image):
    from io import BytesIO
    buf = BytesIO()
    image.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _ocr_image(image, pytesseract):
    """Upscale and enhance a scanned page before OCR. Returns plain text only."""
    from PIL import ImageOps, ImageEnhance, ImageFilter
    work = ImageOps.exif_transpose(image).convert("L")
    work = ImageOps.autocontrast(work)
    if work.width < 2400:
        scale = min(3.0, 2400 / max(1, work.width))
        work = work.resize((int(work.width * scale), int(work.height * scale)))
    work = ImageEnhance.Contrast(work).enhance(1.7)
    work = ImageEnhance.Sharpness(work).enhance(1.4)
    work = work.filter(ImageFilter.SHARPEN)
    try:
        return pytesseract.image_to_string(work, config="--oem 3 --psm 4 -l eng")
    except Exception:
        return pytesseract.image_to_string(work, config="--oem 3 --psm 6")


def _extract_question_paper(data, filename):
    import pytesseract
    from PIL import Image
    from io import BytesIO

    texts, images = [], []

    def add_page(img, ocr_text=None):
        images.append(_pil_to_png_bytes(img))
        texts.append(ocr_text if ocr_text is not None else _ocr_image(img, pytesseract))

    if filename.lower().endswith(".pdf"):
        try:
            import fitz
            pdf = fitz.open(stream=data, filetype="pdf")
            for page in pdf:
                pix = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
                image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                native = (page.get_text("text") or "").strip()
                if len(re.sub(r"\s", "", native)) >= 80:
                    images.append(_pil_to_png_bytes(image))
                    texts.append(native)
                else:
                    add_page(image)
            return "\n\n".join(texts), images
        except ImportError:
            pass
        try:
            from pdf2image import convert_from_bytes
            for img in convert_from_bytes(data, dpi=300):
                add_page(img)
            return "\n\n".join(texts), images
        except Exception as exc:
            raise RuntimeError(
                "PDF rendering requires PyMuPDF (recommended: add `pymupdf` to requirements.txt) "
                "or pdf2image with Poppler installed."
            ) from exc
    else:
        image = Image.open(BytesIO(data))
        image = image.convert("RGB")
        add_page(image)
        return "\n\n".join(texts), images


def _render_question_markdown(body):
    if not body or not str(body).strip():
        return
    st.markdown(body)


def _split_ocr_questions(text):
    text = _normalise_ocr_math(text.replace("\r", "\n"))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    items, parent, active_no, active_lines = [], None, None, []

    def flush():
        nonlocal active_no, active_lines
        body = "\n".join(active_lines).strip()
        body = re.sub(r"\s+(?:\d+\s*\+\s*\d+)\s*$", "", body).strip()
        if active_no is not None and body:
            items.append((active_no, body))
        active_no, active_lines = None, []

    for line in lines:
        main = re.match(r"^(\d{1,3}|II|IH|Il|Hl|HI|H1|I{1,3})\s*[.)]\s*(.*)$", line, re.I)
        if main:
            flush()
            raw_parent = main.group(1).upper()
            parent = {"I": "1", "II": "2", "III": "3", "IH": "11", "IL": "11", "HL": "11", "HI": "11", "H1": "11"}.get(raw_parent, raw_parent)
            rest = main.group(2).strip()
            inline_sub = re.match(r"^\(?([a-h])\)\s*(.*)$", rest, re.I)
            if inline_sub:
                active_no = f"{parent}({inline_sub.group(1).lower()})"
                if inline_sub.group(2):
                    active_lines.append(inline_sub.group(2))
            else:
                active_no = parent
                if rest:
                    active_lines.append(rest)
            continue

        sub = re.match(r"^\(?([a-h])\)\s*(.*)$", line, re.I)
        if sub and parent is not None:
            flush()
            active_no = f"{parent}({sub.group(1).lower()})"
            if sub.group(2):
                active_lines.append(sub.group(2))
            continue

        if active_no is not None:
            active_lines.append(line)
    flush()
    return [(n, q.strip()) for n, q in items if q.strip()]


def _import_section(store):
    st.markdown(tr("#### 📄 Smart PDF / Scanned Image Importer"))
    st.caption(
        "Upload a text-based or scanned PDF, JPG or JPEG. Scanned pages are rendered at high resolution "
        "and OCR-processed. Mathematical OCR is not perfectly reliable, so the original page image is "
        "always shown for faithful preview — correct the text/LaTeX before importing."
    )
    up = st.file_uploader(tr("Upload Question Paper"), type=["pdf", "png", "jpg", "jpeg"], key="import_file")
    c1, c2 = st.columns(2)
    default_marks = c1.number_input(tr("Marks per imported question"), 0.5, 100.0, 5.0, 0.5)
    itype = c2.selectbox(tr("Import as type"), ["long", "short", "code"], format_func=lambda c: tr(QUESTION_TYPES[c]))
    if up is None and not ss.get("import_extracted_text") and not ss.get("import_extracted_pages"):
        return

    if up is not None and st.button(tr("🚀 Process & Import Questions"), **STRETCH):
        try:
            with st.spinner(tr("Reading the paper…")):
                extracted, page_images = _extract_question_paper(up.getvalue(), up.name)
            if not (extracted or "").strip() and not page_images:
                st.error(tr("OCR could not extract readable text."))
                return
            ss.pop("import_review_text", None)
            ss.pop("import_preview_items", None)
            ss["import_extracted_text"] = extracted or ""
            ss["import_extracted_pages"] = page_images
            ss["import_extracted_name"] = up.name
            ss["import_extracted_type"] = itype
            ss["import_extracted_marks"] = float(default_marks)
            st.rerun()
        except ImportError as e:
            st.error(trf("Importer needs extra packages: {0}. See requirements.txt.", e))
            return
        except Exception as e:
            st.error(trf("Import error: {0}", e))
            return

    extracted = ss.get("import_extracted_text")
    page_images = ss.get("import_extracted_pages") or []
    if not extracted and not page_images:
        return

    st.markdown("**Review and correct the extracted text before creating questions.**")
    st.info(
        "Mathematical formulae in scans are often imperfect after OCR. "
        "**Use the original page image below as the authoritative view.** "
        "Edit the text and write important equations in LaTeX "
        r"(e.g. `$\psi(x)$`, `$$-\cot z=\sqrt{(z_0/z)^2-1}$$`)."
    )
    st.caption(
        r"LaTeX examples: `$\sin^2 x$`, `$\frac{x^3}{3!}$`, "
        r"`$\frac{ds}{dt}=e^{-t}$`, `$\begin{bmatrix}1&2\\3&4\end{bmatrix}$`, "
        r"`$$V(x)=\begin{cases}-V_0 & |x|\le a\\ 0 & |x|>a\end{cases}$$`."
    )

    if page_images:
        st.markdown("##### Original uploaded page(s) — authoritative preview")
        tabs = st.tabs([f"Page {i + 1}" for i in range(len(page_images))])
        for i, (tab, png) in enumerate(zip(tabs, page_images)):
            with tab:
                st.image(png, use_container_width=True, caption=f"Original page {i + 1}")

    reviewed = st.text_area(
        "Extracted question paper text (editable)",
        value=extracted or "",
        height=360,
        key="import_review_text",
    )
    if st.button("Preview questions detected", key="preview_import_questions"):
        ss["import_preview_items"] = _split_ocr_questions(reviewed)

    parsed = ss.get("import_preview_items", [])
    if parsed:
        st.write(f"Detected **{len(parsed)}** question/subquestion(s).")
        for qno, body in parsed:
            with st.expander(f"Question {qno}", expanded=True):
                if page_images:
                    c_img, c_txt = st.columns([1.1, 1])
                    with c_img:
                        st.caption("Original scan")
                        st.image(page_images[0], use_container_width=True)
                    with c_txt:
                        st.caption("Text / LaTeX preview (edit above if needed)")
                        _render_question_markdown(body)
                else:
                    _render_question_markdown(body)

    if st.button("Import reviewed questions into Question Bank", type="primary", key="confirm_import_questions"):
        parsed = _split_ocr_questions(reviewed)
        if not parsed:
            st.warning(
                "No numbered questions were detected. "
                "Add question numbers (e.g. 8. or 8(a)) and preview again."
            )
            return
        added, skipped = 0, []
        for qno, body in parsed:
            number = qno
            if store.number_exists(number):
                skipped.append(number)
                continue
            store.add_question({
                "number": number,
                "identifier": "Imported — review mathematical notation",
                "type": ss.get("import_extracted_type", itype),
                "question": body,
                "options": [],
                "answer": (
                    "Faculty review required. "
                    "Verify mathematical symbols and notation against the original paper."
                ),
                "max_marks": float(ss.get("import_extracted_marks", default_marks)),
            })
            added += 1
        ss.pop("import_extracted_text", None)
        ss.pop("import_extracted_pages", None)
        ss.pop("import_preview_items", None)
        ss.pop("import_review_text", None)
        ss["form_success"] = (
            f"Imported {added} question(s). Check every formula against the original scan before publishing."
            + (f" Skipped duplicate numbers: {', '.join(skipped)}." if skipped else "")
        )
        st.rerun()


def render_creator(store):
    banner(tr("✍️ Question Creator Studio"), trf("{0} — numbering, weightage, editing and import", store.dept))
    _flash()
    _bengali_helper_panel()
    _add_section(store)
    st.markdown("---")
    qs = _bank_overview(store)
    st.markdown("---")
    _edit_section(store, qs)
    st.markdown("---")
    _import_section(store)


# ======================================================================
# VIEWS/EVALUATION — Teacher evaluation & marking dashboard + report-card finalisation.
# ======================================================================
STATUS = {"submitted": "PENDING ⏳", "in_review": "IN REVIEW ✏️", "finalized": "FINALISED ✅"}


def _show_files(store, sub, qid, files):
    for slot, f in files.items():
        data = store.read_upload(f.get("path", ""))
        label = "Code file" if slot == "code_file" else "Document / image"
        st.markdown(f"📎 **{label}:** `{f['name']}`")
        if data is None:
            st.warning(tr("File is missing in storage."))
            continue
        low = f["name"].lower()
        if low.endswith((".png", ".jpg", ".jpeg")):
            try:
                st.image(data, width=520)
            except Exception:
                st.warning(tr("Preview not available — use the download button."))
        elif low.endswith((".py", ".txt")):
            st.code(data.decode("utf-8", errors="replace")[:20000], language="python")
        st.download_button(trf("📥 Download {0}", f['name']), data, file_name=f["name"],
                           key=f"dl_{sub['submission_id']}_{qid}_{slot}")


def _answer_block(store, sub, q):
    a = sub["answers"].get(str(q["id"]), {})
    if q["type"] == "mcq":
        ok = a.get("choice") == q["answer"]
        key = q["answer"]
        if ok:
            st.success(trf("Student choice: **{0}** — Correct ✅", a.get('choice')))
        else:
            st.error(trf("Student choice: **{0}** — Incorrect ❌ · Key: **{1}**", a.get('choice'), key))
        return
    if a.get("text", "").strip():
        st.info(trf("**Typed answer**\n\n{0}", a['text']))
    if a.get("code", "").strip():
        st.markdown(tr("**Submitted code (never executed):**"))
        st.code(a["code"], language="python")
    if not a.get("files") and not a.get("text", "").strip() and not a.get("code", "").strip():
        st.warning(tr("No answer provided."))
    _show_files(store, sub, q["id"], a.get("files", {}))
    st.caption(trf("Model key / rubric: {0}", q['answer'] or '—'))


def _collect_marks(sub):
    marks = dict(sub.get("marks", {}))
    remarks = dict(sub.get("remarks", {}))
    sid = sub["submission_id"]
    for q in sub["paper"]:
        if q["type"] == "mcq":
            continue
        qid = str(q["id"])
        marks[qid] = float(ss.get(f"mark_{sid}_{qid}", marks.get(qid, 0.0)))
        remarks[qid] = ss.get(f"remark_{sid}_{qid}", remarks.get(qid, ""))
    return marks, remarks, ss.get(f"feedback_{sid}", sub.get("overall_feedback", ""))


def _save(store, sub, finalize, user):
    marks, remarks, feedback = _collect_marks(sub)
    updates = {"marks": marks, "remarks": remarks, "overall_feedback": feedback, "status": "in_review"}
    if finalize:
        updates.update(status="finalized", evaluated_by=user["username"], evaluated_at=now_str(),
                       evaluated_by_name=full_name_of(store.dept, user["username"]))
    new = store.update_submission(sub["submission_id"], updates)
    if finalize:
        audit("evaluation_finalized", user["username"], f"{store.dept}/{sub['submission_id']}")
        try:
            store.save_report(sub["submission_id"], build_report_pdf(new, store.dept))
            ss["form_success"] = f"✅ Finalised {sub['submission_id']} — report card generated."
        except ImportError:
            ss["form_success"] = "Finalised, but PDF support (reportlab) is not installed — run: pip install reportlab"
    else:
        ss["form_success"] = f"Progress saved for {sub['submission_id']}."
    st.rerun()


def render_evaluation(store, user):
    banner(tr("👨‍🏫 Evaluation & Marking Dashboard"), trf("{0} — review code and scripts, award marks, issue report cards", store.dept))
    if "form_success" in ss:
        st.success(tr(ss.pop("form_success")))

    subs = store.submissions()
    if not subs:
        st.info(tr("No student submissions yet."))
        return
    test_titles = {}
    for s in subs:
        test_titles[s.get("test_id") or "-"] = s.get("test_title") or "—"
    if len(test_titles) > 1:
        tsel = st.selectbox(tr("Test"), ["all"] + list(test_titles), key=f"ev_test_{lang()}",
                            format_func=lambda i: tr("All tests") if i == "all" else test_titles[i])
        if tsel != "all":
            subs = [s for s in subs if (s.get("test_id") or "-") == tsel]
    counts = {k: sum(s["status"] == k for s in subs) for k in STATUS}
    c1, c2, c3 = st.columns(3)
    c1.metric(tr("Pending"), counts["submitted"])
    c2.metric(tr("In review"), counts["in_review"])
    c3.metric(tr("Finalised"), counts["finalized"])

    flt = st.radio(tr("Show"), ["All", "Pending", "In review", "Finalised"], horizontal=True, format_func=tr)
    want = {"All": None, "Pending": "submitted", "In review": "in_review", "Finalised": "finalized"}[flt]
    shown = [s for s in subs if want is None or s["status"] == want]
    if not shown:
        st.info(tr("Nothing in this category."))
        return
    labels = {f"{s['submission_id']} — {s['student_name']} (Roll {s['roll_no']}) [{tr(STATUS[s['status']])}]"
              + (f" · {s['test_title']}" if s.get("test_title") else "") + (" ⚠️" if s.get("late") else ""): s["submission_id"]
              for s in shown}
    sid = labels[st.selectbox(tr("Select submission"), list(labels))]
    sub = store.get_submission(sid)
    finalized = sub["status"] == "finalized"

    st.markdown(trf("### {0} · Roll {1} · `{2}`", sub['student_name'], sub['roll_no'], sid))
    st.caption(trf("Submitted {0}", sub['timestamp']))
    if sub.get("test_title"):
        st.caption(trf("Assessment: {0}", sub["test_title"]))
    if sub.get("late"):
        st.warning(tr("⚠️ Late submission — it arrived after the deadline."))
    if sub.get("auto_submitted"):
        st.info(tr("⏰ Auto-submitted when the time limit ended."))
    live_marks = _collect_marks(sub)[0] if not finalized else sub["marks"]
    t = totals({**sub, "marks": live_marks})
    m1, m2, m3, m4 = st.columns(4)
    m1.metric(tr("Marks"), f"{t['obtained']:.1f} / {t['max']:.1f}")
    m2.metric(tr("Percentage"), f"{t['percent']:.1f}%")
    m3.metric(tr("Grade"), t["grade"])
    m4.metric(tr("Result"), tr("PASS") if t["passed"] else tr("FAIL"))
    st.markdown("---")

    for q in sub["paper"]:
        qid = str(q["id"])
        with st.expander(trf("Q{0} · {1:.1f} marks · {2}", q["number"], q["max_marks"], q["type"].upper())
                         + (f" · {q['identifier']}" if q.get("identifier") else ""), expanded=True):
            st.markdown(f"**{q['question']}**")
            _answer_block(store, sub, q)
            if q["type"] == "mcq":
                st.caption(trf("Auto-awarded: {0:.1f} / {1:.1f}", sub['marks'].get(qid, 0), q['max_marks']))
            elif finalized:
                st.markdown(trf("**Awarded:** {0:.1f} / {1:.1f}  \n**Remark:** {2}", sub['marks'].get(qid, 0), q['max_marks'], sub.get('remarks', {}).get(qid) or '—'))
            else:
                a, b = st.columns([1, 3])
                a.number_input(trf("Marks (max {0:.1f})", q['max_marks']), 0.0, float(q["max_marks"]), step=0.5,
                               value=min(float(sub["marks"].get(qid, 0.0)), float(q["max_marks"])),
                               key=f"mark_{sid}_{qid}")
                b.text_input(tr("Faculty remark"), value=sub.get("remarks", {}).get(qid, ""),
                             placeholder=tr("e.g. Correct logic, missing edge-case handling"), key=f"remark_{sid}_{qid}")

    if finalized:
        st.markdown(trf("**Overall feedback:** {0}", sub.get('overall_feedback') or '—'))
        st.caption(trf("Finalised by {0} on {1}", person_name(store.dept, sub.get('evaluated_by'), sub.get('evaluated_by_name')), sub.get('evaluated_at')))
        _report_download(store, sub)
        if st.button(tr("🔓 Re-open for editing"), **STRETCH):
            store.update_submission(sid, {"status": "in_review"})
            audit("evaluation_reopened", user["username"], f"{store.dept}/{sid}")
            st.rerun()
    else:
        st.text_area(tr("Overall feedback for the student"), value=sub.get("overall_feedback", ""), key=f"feedback_{sid}")
        b1, b2 = st.columns(2)
        if b1.button(tr("💾 Save Progress"), **STRETCH):
            _save(store, sub, False, user)
        if b2.button(tr("✅ Finalise & Generate Report Card"), type="primary", **STRETCH):
            _save(store, sub, True, user)

    with st.expander(tr("⚠️ Danger zone")):
        ok = st.checkbox(tr("I understand this permanently deletes the submission and its files"), key=f"del_ok_{sid}")
        if st.button(tr("🗑️ Delete submission"), disabled=not ok, key=f"del_{sid}"):
            store.delete_submission(sid)
            audit("submission_deleted", user["username"], f"{store.dept}/{sid}")
            st.rerun()


def _report_download(store, sub):
    st.download_button(tr("🖨️ Printable report card — English + বাংলা (HTML)"), build_report_html(sub, store.dept).encode("utf-8"),
                       file_name=f"ReportCard_{sub['submission_id']}.html", mime="text/html", key=f"rch_{sub['submission_id']}", **STRETCH)
    try:
        data = build_report_pdf(sub, store.dept)
        st.download_button(tr("📄 Download Report Card (PDF)"), data, file_name=f"ReportCard_{sub['submission_id']}.pdf",
                           mime="application/pdf", key=f"rc_{sub['submission_id']}", **STRETCH)
    except ImportError:
        st.error(tr("Install reportlab to generate PDFs: pip install reportlab"))


# ======================================================================
# VIEWS/LIBRARY — Departmental library: catalogue, circulation, fines.
# ======================================================================
def _open_linked_material(mid, lcode):
    ss[f"mat_choice_{lcode}"] = mid
    goto(P_MATERIALS)


# ====================================================================== departmental stock register
P_STOCK = "📦 Stock Register"
TEACHER_PAGES.add(P_STOCK)
STOCK_CATEGORIES = ["Furniture", "Boards", "Electricals", "Lab Instruments", "Glassware", "Computers & Electronics", "Other"]
STOCK_CONDITIONS = ["Working", "Needs repair", "Not working"]
BN.update({
    "📦 Stock Register": "📦 স্টক রেজিস্টার", "📋 Register": "📋 রেজিস্টার", "➕ Add Item": "➕ সামগ্রী যোগ",
    "✏️ Update / Write-off": "✏️ হালনাগাদ / বাতিল",
})


def _stock_key(store):
    return f"departments/{store.slug}/stock/register"


def stock_items(store):
    return doc_get(_stock_key(store), []) or []


@locked
def stock_add(store, rec, user):
    items = stock_items(store)
    code = DEPT_CODES.get(store.slug, store.slug.upper()[:6])
    rec["id"] = secrets.token_hex(4)
    rec["stock_no"] = rec["stock_no"] or f"{code}-ST-{len(items) + 1:04d}"
    rec["history"] = [f"{now_str()} · {user}: added, qty {rec['qty']}"]
    items.append(rec)
    doc_put(_stock_key(store), items)
    return rec["stock_no"]


@locked
def stock_update(store, sid, changes, note, user, write_off=0):
    items = stock_items(store)
    it = next((i for i in items if i["id"] == sid), None)
    if not it or write_off > it["qty"]:
        return False
    it.update(changes)
    if write_off:
        it["qty"] -= write_off
        it["written_off"] = it.get("written_off", 0) + write_off
    it.setdefault("history", []).append(f"{now_str()} · {user}: {note}")
    doc_put(_stock_key(store), items)
    return True


def render_stock(store, user):
    banner(tr("📦 Stock Register"), store.dept)
    if not can_manage(user, store.dept):
        st.info("Only faculty of this department and the administrator can open the Stock Register.")
        return
    if "stock_msg" in st.session_state:
        st.success(st.session_state.pop("stock_msg"))
    items = stock_items(store)
    t_reg, t_add, t_upd = st.tabs([tr("📋 Register"), tr("➕ Add Item"), tr("✏️ Update / Write-off")])

    with t_reg:
        if not items:
            st.info("No items in the stock register yet.")
        else:
            cat = st.selectbox("Category", ["All"] + STOCK_CATEGORIES, key="stk_filter")
            df = pd.DataFrame([{
                "Stock No.": i["stock_no"], "Item": i["item"], "Category": i["category"], "Quantity": i["qty"],
                "Written off": i.get("written_off", 0), "Unit cost": i["cost"], "Value": i["qty"] * i["cost"],
                "Purchase date": i["bought"], "Bill No.": i["bill"], "Supplier": i["supplier"],
                "Location": i["location"], "Condition": i["condition"], "Verified on": i.get("verified", ""),
                "Remarks": i["remarks"]} for i in items if cat in ("All", i["category"])])
            show_df(df)
            if len(df):
                st.markdown(f"**Total value:** ₹{df['Value'].sum():,.2f}")
                st.download_button("⬇️ Download register (CSV)", df.to_csv(index=False).encode("utf-8-sig"),
                                   f"stock_register_{store.slug}.csv", "text/csv", key="stk_csv")

    with t_add:
        with st.form("stk_add", clear_on_submit=True):
            item = st.text_input("Item name *")
            c1, c2, c3 = st.columns(3)
            cat = c1.selectbox("Category", STOCK_CATEGORIES)
            qty = c2.number_input("Quantity", min_value=1, value=1, step=1)
            cost = c3.number_input("Unit cost (₹)", min_value=0.0, value=0.0)
            bought = c1.date_input("Purchase date", value=None, format="DD/MM/YYYY")
            bill = c2.text_input("Bill No.")
            supplier = c3.text_input("Supplier")
            stock_no = c1.text_input("Stock No. (blank = automatic)")
            location = c2.text_input("Location")
            condition = c3.selectbox("Condition", STOCK_CONDITIONS)
            remarks = st.text_input("Remarks")
            if st.form_submit_button("Add to register"):
                if not item.strip():
                    st.error("Please enter the item name.")
                else:
                    no = stock_add(store, {
                        "item": item.strip(), "category": cat, "qty": int(qty), "cost": float(cost),
                        "bought": bought.isoformat() if bought else "", "bill": bill.strip(),
                        "supplier": supplier.strip(), "stock_no": stock_no.strip(), "location": location.strip(),
                        "condition": condition, "remarks": remarks.strip()}, user["username"])
                    st.session_state["stock_msg"] = f"Added: {no}"
                    st.rerun()

    with t_upd:
        if not items:
            st.info("Add an item first.")
            return
        by_id = {i["id"]: i for i in items}
        sid = st.selectbox("Item", list(by_id), key="stk_pick",
                           format_func=lambda k: f"{by_id[k]['stock_no']} · {by_id[k]['item']}")
        it = by_id[sid]
        with st.form(f"stk_upd_{sid}"):
            qty = st.number_input("Correct quantity", min_value=0, value=int(it["qty"]), step=1)
            location = st.text_input("Location", it["location"])
            condition = st.selectbox("Condition", STOCK_CONDITIONS, index=STOCK_CONDITIONS.index(it["condition"]))
            verified = st.date_input("Physically verified on", value=None, format="DD/MM/YYYY")
            remarks = st.text_input("Remarks", it["remarks"])
            if st.form_submit_button("Save changes"):
                ch = {"qty": int(qty), "location": location.strip(), "condition": condition, "remarks": remarks.strip()}
                if verified:
                    ch["verified"] = verified.isoformat()
                stock_update(store, sid, ch, f"updated, qty {int(qty)}, {condition}", user["username"])
                st.session_state["stock_msg"] = "Saved."
                st.rerun()
        if it["qty"] > 0:
            with st.form(f"stk_off_{sid}", clear_on_submit=True):
                n = st.number_input("Quantity to write off", min_value=1, max_value=int(it["qty"]), value=1, step=1)
                reason = st.text_input("Reason (breakage, loss, disposal) *")
                if st.form_submit_button("Write off"):
                    if not reason.strip():
                        st.error("Please give the reason.")
                    elif stock_update(store, sid, {}, f"wrote off {int(n)}: {reason.strip()}", user["username"], int(n)):
                        st.session_state["stock_msg"] = "Written off."
                        st.rerun()
        st.caption("History")
        for line in reversed(it.get("history", [])):
            st.text(line)


def render_library(store, user):
    banner(tr("📖 Department Library"), tr("Catalogue, issue & return, fines and library reports for this department"))
    can_edit = bool(user and can_manage(user, store.dept))
    settings = store.library_settings()
    currency = settings.get("currency") or "₹"

    if can_edit:
        tabs = st.tabs([
            tr("📚 Catalogue"),
            tr("➕ Add / Accession"),
            tr("🔄 Issue & Return"),
            tr("💰 Fines"),
            tr("📄 Scanned registers"),
            tr("📊 Library Reports"),
            tr("⚙️ Library Settings"),
        ])
        with tabs[0]:
            _lib_catalogue_view(store, can_edit=True)
        with tabs[1]:
            _lib_accession(store, user)
        with tabs[2]:
            _lib_circulation(store, user, settings)
        with tabs[3]:
            _lib_fines(store, settings, currency)
        with tabs[4]:
            _lib_scanned_docs(store, user, can_edit=True)
        with tabs[5]:
            _lib_reports(store, settings, currency)
        with tabs[6]:
            _lib_settings(store, settings)
    else:
        st.info(tr("Browse the departmental catalogue. Faculty manage issue, return and fines."))
        t1, t2, t3 = st.tabs([tr("📚 Catalogue"), tr("My Loans"), tr("📄 Scanned registers")])
        with t1:
            _lib_catalogue_view(store, can_edit=False)
        with t2:
            _lib_student_loans(store)
        with t3:
            _lib_scanned_docs(store, user, can_edit=False)


def _lib_catalogue_view(store, can_edit=False):
    books = store.library_catalogue()
    if not books:
        st.info(tr("No books in the catalogue yet."))
        return
    q = st.text_input(tr("Search catalogue"), placeholder=tr("Title / Author / Accession / ISBN"), key="lib_search")
    cats = [tr("All categories")] + sorted({b.get("category") or "General" for b in books})
    c1, c2, c3 = st.columns(3)
    cat = c1.selectbox(tr("Category"), cats, key="lib_cat")
    avail_only = c2.checkbox(tr("Available only"), key="lib_avail")
    show_wd = c3.checkbox(tr("Show withdrawn"), key="lib_wd") if can_edit else False

    def match(b):
        if not show_wd and b.get("status") == "withdrawn":
            return False
        if avail_only and int(b.get("copies_available") or 0) < 1:
            return False
        if cat != tr("All categories") and (b.get("category") or "General") != cat:
            if (b.get("category") or "General") not in (cat, tr(cat) if isinstance(cat, str) else cat):
                return False
        if q:
            blob = " ".join(str(b.get(k) or "") for k in
                            ("title", "author", "accession_no", "isbn", "publisher")).lower()
            if q.strip().lower() not in blob:
                return False
        return True

    mats = {m["id"]: m for m in store.materials()}
    rows, matched_books = [], []
    for b in books:
        if not match(b):
            continue
        matched_books.append(b)
        rows.append({
            "ID": b.get("id"),
            tr("Accession No."): b.get("accession_no"),
            tr("Title"): b.get("title"),
            tr("Author"): b.get("author"),
            tr("Category"): b.get("category"),
            tr("Copies"): f"{b.get('copies_available', 0)} / {b.get('copies_total', 0)}",
            tr("Location"): b.get("location") or "—",
            tr("Status"): tr(b.get("status") or "available"),
            "Digital Copy": "Yes" if b.get("linked_material_id") in mats else "—",
        })
    if not rows:
        st.info(tr("No books in the catalogue yet."))
        return
    df = pd.DataFrame(rows)
    st.dataframe(df.drop(columns=["ID"], errors="ignore"), hide_index=True, use_container_width=True)

    linked_books = [b for b in matched_books if b.get("linked_material_id") in mats]
    if linked_books:
        st.markdown("#### 📖 Digital Books Linked for Chapter Search & Study Guides")
        for b in linked_books:
            mid = b["linked_material_id"]
            c_info, c_btn = st.columns([3, 1.5])
            c_info.markdown(f"**{b.get('title')}** (`{b.get('accession_no')}`)")
            c_btn.button(
                tr("🔎 Search Chapters & Summarise"),
                key=f"lib_open_mat_{b.get('id')}",
                on_click=_open_linked_material,
                args=(mid, lang()),
                **STRETCH,
            )

    st.download_button(
        tr("Download catalogue (CSV)"),
        pd.DataFrame(books).to_csv(index=False).encode("utf-8-sig"),
        file_name=f"{store.slug}_library_catalogue.csv",
        mime="text/csv",
        key="lib_cat_dl",
    )

    if can_edit and books:
        st.markdown("---")
        st.markdown(tr("Edit book"))
        options = {f"{b.get('accession_no')} — {b.get('title')}": b.get("id") for b in books}
        sel = st.selectbox(tr("Select book"), list(options), key="lib_edit_sel")
        bid = options[sel]
        book = next(b for b in books if b.get("id") == bid)
        mat_opts = [""] + list(mats)
        cur_mid = book.get("linked_material_id") if book.get("linked_material_id") in mats else ""
        with st.form(f"lib_edit_{bid}"):
            t = st.text_input(tr("Title"), value=book.get("title") or "")
            a = st.text_input(tr("Author"), value=book.get("author") or "")
            pub = st.text_input(tr("Publisher"), value=book.get("publisher") or "")
            yr = st.text_input(tr("Year"), value=book.get("year") or "")
            isbn = st.text_input(tr("ISBN"), value=book.get("isbn") or "")
            cat_e = st.selectbox(
                tr("Category"), LIBRARY_CATEGORIES,
                index=LIBRARY_CATEGORIES.index(book.get("category"))
                if book.get("category") in LIBRARY_CATEGORIES else 0,
            )
            copies = st.number_input(tr("Number of copies"), min_value=1, value=int(book.get("copies_total") or 1))
            loc = st.text_input(tr("Shelf / Location"), value=book.get("location") or "")
            linked_mid = st.selectbox(
                tr("Link to Digital Book / Study Material (optional)"),
                mat_opts,
                index=mat_opts.index(cur_mid),
                format_func=lambda x: tr("None") if not x else f"{x} · {mats[x]['title']}",
            )
            if st.form_submit_button(tr("💾 Save Progress"), type="primary"):
                store.update_book(bid, {
                    "title": t, "author": a, "publisher": pub, "year": yr, "isbn": isbn,
                    "category": cat_e, "copies_total": copies, "location": loc,
                    "linked_material_id": linked_mid,
                })
                st.success(tr("Book updated."))
                st.rerun()
        if book.get("status") != "withdrawn":
            if st.button(tr("Withdraw book"), key=f"lib_wd_{bid}"):
                store.withdraw_book(bid)
                st.success(tr("Book withdrawn from circulation."))
                st.rerun()


def _lib_accession(store, user):
    st.markdown(tr("Add book to catalogue"))
    mats = {m["id"]: m for m in store.materials()}
    mat_opts = [""] + list(mats)
    with st.form("lib_add_book"):
        c1, c2 = st.columns(2)
        acc = c1.text_input(tr("Accession number (leave blank to auto-generate)"))
        title = c2.text_input(tr("Title") + " *")
        author = c1.text_input(tr("Author"))
        pub = c2.text_input(tr("Publisher"))
        year = c1.text_input(tr("Year"))
        isbn = c2.text_input(tr("ISBN"))
        cat = c1.selectbox(tr("Category"), LIBRARY_CATEGORIES)
        copies = c2.number_input(tr("Number of copies"), min_value=1, value=1)
        loc = st.text_input(tr("Shelf / Location"))
        linked_mid = st.selectbox(
            tr("Link to Digital Book / Study Material (optional)"),
            mat_opts,
            format_func=lambda x: tr("None") if not x else f"{x} · {mats[x]['title']}",
        )
        if st.form_submit_button(tr("➕ Add / Accession"), type="primary"):
            rec, err = store.add_book({
                "accession_no": acc, "title": title, "author": author, "publisher": pub,
                "year": year, "isbn": isbn, "category": cat, "copies_total": copies, "location": loc,
                "linked_material_id": linked_mid,
            }, user_name=user.get("username") if user else "")
            if err:
                st.error(tr(err))
            else:
                st.success(tr("Book added successfully.") + f" ({rec.get('accession_no')})")
                audit("library_book_added", user["username"] if user else "-", f"{store.dept}/{rec.get('accession_no')}")
                st.rerun()

    st.markdown("---")
    st.markdown(tr("Import books from CSV"))
    st.caption(tr("CSV columns: accession_no (optional), title, author, publisher, year, isbn, category, copies, location"))
    up = st.file_uploader("CSV", type=["csv"], key="lib_csv")
    if up is not None:
        try:
            df = pd.read_csv(up)
            df.columns = [str(c).strip().lower() for c in df.columns]
            added = skipped = 0
            for _, row in df.iterrows():
                title = str(row.get("title") or "").strip()
                if not title:
                    skipped += 1
                    continue
                copies = 1
                try:
                    copies = max(1, int(float(row.get("copies") or 1)))
                except (TypeError, ValueError):
                    pass
                rec, err = store.add_book({
                    "accession_no": str(row.get("accession_no") or "").strip(),
                    "title": title,
                    "author": str(row.get("author") or "").strip(),
                    "publisher": str(row.get("publisher") or "").strip(),
                    "year": str(row.get("year") or "").strip(),
                    "isbn": str(row.get("isbn") or "").strip(),
                    "category": str(row.get("category") or "General").strip() or "General",
                    "copies_total": copies,
                    "location": str(row.get("location") or "").strip(),
                }, user_name=user.get("username") if user else "")
                if err:
                    skipped += 1
                else:
                    added += 1
            st.success(trf("Books imported: {0} added, {1} skipped (duplicates or invalid).", added, skipped))
            if added:
                audit("library_csv_import", user["username"] if user else "-", f"{store.dept}/{added}")
                st.rerun()
        except Exception as e:
            st.error(str(e))


def _lib_circulation(store, user, settings):
    books = [b for b in store.library_catalogue()
             if b.get("status") != "withdrawn" and int(b.get("copies_available") or 0) > 0]
    st.markdown(tr("Issue a book"))
    with st.form("lib_issue"):
        labels = {}
        if books:
            labels = {f"{b.get('accession_no')} — {b.get('title')} ({b.get('copies_available')} avail.)": b.get("id")
                      for b in books}
            book_label = st.selectbox(tr("Select book (available only)"), list(labels))
        else:
            st.warning(tr("No available copies of this book."))
            book_label = None
        mtype_labels = [tr("Student (from roster)"), tr("Faculty / Staff"), tr("Other member")]
        mtype = st.selectbox(tr("Member type"), mtype_labels)
        mt = "student"
        if mtype == tr("Faculty / Staff"):
            mt = "faculty"
        elif mtype == tr("Other member"):
            mt = "other"

        roster = store.roster()
        if mt == "student" and roster:
            opts = {f"{v.get('roll')} — {v.get('name')}": k for k, v in roster.items()}
            pick = st.selectbox(tr("Roll number"), list(opts))
            member_id = roster[opts[pick]]["roll"]
            member_name = roster[opts[pick]]["name"]
        else:
            member_id = st.text_input(tr("Member ID / Username") if mt != "student" else tr("Roll number"))
            member_name = st.text_input(tr("Member name"))
        due_days = st.number_input(tr("Loan period (days)"), min_value=1, value=int(settings.get("loan_days") or 14))
        notes = st.text_input(tr("Notes"))
        if st.form_submit_button(tr("Issue book"), type="primary"):
            if not books or not book_label:
                st.error(tr("No available copies of this book."))
            elif not str(member_id or "").strip():
                st.error("Member required.")
            else:
                bid = labels[book_label]
                issue, err = store.issue_book(
                    bid, mt, member_id, member_name,
                    issued_by=user.get("username") if user else "",
                    notes=notes, due_days=int(due_days),
                )
                if err:
                    st.error(tr(err))
                else:
                    st.success(trf("Book issued successfully. Due: {0}", issue["due_at"][:10]))
                    audit("library_issue", user["username"] if user else "-", f"{store.dept}/{issue['accession_no']}")
                    st.rerun()

    st.markdown("---")
    st.markdown(tr("Active loans"))
    issues = [i for i in store.library_issues() if i.get("status") == "issued"]
    if not issues:
        st.info(tr("No active loans."))
        return
    for i in issues:
        i["_fine_now"] = store._fine_for_issue(i, settings)
        due = parse_dt(i.get("due_at"))
        i["_overdue"] = bool(due and now() > due)

    issues_sorted = sorted(issues, key=lambda x: x.get("due_at") or "")
    for iss in issues_sorted:
        overdue_tag = " ⚠️" if iss.get("_overdue") else ""
        with st.expander(
            f"{iss.get('accession_no')} — {iss.get('title')} → {iss.get('member_name')} ({iss.get('member_id')})"
            f" · due {str(iss.get('due_at') or '')[:10]}{overdue_tag}"
        ):
            c1, c2, c3 = st.columns(3)
            c1.write(f"**{tr('Issued on')}:** {str(iss.get('issued_at') or '')[:16]}")
            c2.write(f"**{tr('Due on')}:** {str(iss.get('due_at') or '')[:10]}")
            c3.write(f"**{tr('Fine amount')}:** {settings.get('currency', '₹')}{iss.get('_fine_now', 0):.2f}")
            if iss.get("notes"):
                st.caption(f"{tr('Notes')}: {iss['notes']}")
            b1, b2, b3 = st.columns(3)
            if b1.button(tr("Return"), key=f"ret_{iss['id']}"):
                out, err = store.return_book(iss["id"], mark_lost=False)
                if err:
                    st.error(tr(err))
                else:
                    fine = float(out.get("fine_amount") or 0)
                    if fine > 0:
                        st.warning(trf("Returned. Fine due: {0} {1}", settings.get("currency", "₹"), f"{fine:.2f}"))
                    else:
                        st.success(tr("Returned with no fine."))
                    audit("library_return", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()
            if b2.button(tr("Renew"), key=f"ren_{iss['id']}"):
                out, err = store.renew_book(iss["id"])
                if err:
                    st.error(tr(err))
                else:
                    st.success(trf("Renewed. New due date: {0}", str(out.get("due_at") or "")[:10]))
                    audit("library_renew", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()
            if b3.button(tr("Mark lost"), key=f"lost_{iss['id']}"):
                out, err = store.return_book(iss["id"], mark_lost=True)
                if err:
                    st.error(tr(err))
                else:
                    st.warning(tr("Book marked as lost. Full replacement fine may apply."))
                    audit("library_lost", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()


def _lib_fines(store, settings, currency):
    issues = store.library_issues()
    rows = []
    for i in issues:
        if i.get("status") == "issued":
            fine = store._fine_for_issue(i, settings)
        else:
            fine = float(i.get("fine_amount") or 0)
        paid = float(i.get("fine_paid") or 0)
        outstanding = max(0.0, fine - paid)
        if outstanding <= 0 and i.get("status") != "issued":
            continue
        if fine <= 0 and i.get("status") == "issued":
            continue
        rows.append({"issue": i, "fine": fine, "paid": paid, "outstanding": outstanding})

    st.markdown(tr("Outstanding fines"))
    if not rows:
        st.success(tr("No outstanding fines."))
    else:
        for r in rows:
            i = r["issue"]
            label = (f"{i.get('accession_no')} — {i.get('member_name')} ({i.get('member_id')}) · "
                     f"{currency}{r['outstanding']:.2f} ({tr(i.get('status') or '')})")
            with st.expander(label):
                st.write(f"**{tr('Fine amount')}:** {currency}{r['fine']:.2f} · "
                         f"**{tr('Amount paid')}:** {currency}{r['paid']:.2f}")
                amt = st.number_input(tr("Amount paid"), min_value=0.0, value=float(r["outstanding"]),
                                      step=1.0, key=f"pay_{i['id']}")
                if st.button(tr("Record fine payment"), key=f"paybtn_{i['id']}"):
                    store.pay_fine(i["id"], amt)
                    st.success(tr("Payment recorded."))
                    st.rerun()

    st.markdown("---")
    st.markdown(tr("Overdue loans"))
    overdue = []
    for i in issues:
        if i.get("status") != "issued":
            continue
        due = parse_dt(i.get("due_at"))
        if due and now() > due:
            days = (now().date() - due.date()).days
            overdue.append({
                tr("Accession No."): i.get("accession_no"),
                tr("Title"): i.get("title"),
                tr("Issued to"): f"{i.get('member_name')} ({i.get('member_id')})",
                tr("Due on"): str(i.get("due_at") or "")[:10],
                tr("Days overdue"): days,
                tr("Fine amount"): f"{currency}{store._fine_for_issue(i, settings):.2f}",
            })
    if overdue:
        st.dataframe(pd.DataFrame(overdue), hide_index=True, use_container_width=True)
    else:
        st.info(tr("No outstanding fines."))


def _lib_reports(store, settings, currency):
    from collections import Counter
    books = store.library_catalogue()
    issues = store.library_issues()
    active = [i for i in issues if i.get("status") == "issued"]
    overdue = [i for i in active if parse_dt(i.get("due_at")) and now() > parse_dt(i.get("due_at"))]
    collected = sum(float(i.get("fine_paid") or 0) for i in issues)
    outstanding = 0.0
    for i in issues:
        fine = store._fine_for_issue(i, settings) if i.get("status") == "issued" else float(i.get("fine_amount") or 0)
        outstanding += max(0.0, fine - float(i.get("fine_paid") or 0))

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(tr("Titles"), len(books))
    c2.metric(tr("Total books"), sum(int(b.get("copies_total") or 0) for b in books))
    c3.metric(tr("Copies on loan"), len(active))
    c4.metric(tr("Overdue count"), len(overdue))
    c5.metric(tr("Fines collected"), f"{currency}{collected:.2f}")
    st.metric(tr("Fines outstanding"), f"{currency}{outstanding:.2f}")

    cnt = Counter(i.get("title") or i.get("accession_no") for i in issues)
    if cnt:
        st.markdown(tr("Most issued titles"))
        top = pd.DataFrame(cnt.most_common(10), columns=[tr("Title"), "Issues"])
        st.bar_chart(top.set_index(tr("Title")))

    st.markdown(tr("Recent issues"))
    recent = sorted(issues, key=lambda x: x.get("issued_at") or "", reverse=True)[:30]
    if recent:
        df = pd.DataFrame([{
            tr("Accession No."): i.get("accession_no"),
            tr("Title"): i.get("title"),
            tr("Issued to"): i.get("member_name"),
            tr("Issued on"): str(i.get("issued_at") or "")[:16],
            tr("Due on"): str(i.get("due_at") or "")[:10],
            tr("Status"): tr(i.get("status") or ""),
            tr("Fine amount"): float(i.get("fine_amount") or 0),
        } for i in recent])
        st.dataframe(df, hide_index=True, use_container_width=True)

    if issues:
        st.download_button(
            tr("Download circulation log (CSV)"),
            pd.DataFrame(issues).to_csv(index=False).encode("utf-8-sig"),
            file_name=f"{store.slug}_library_circulation.csv",
            mime="text/csv",
            key="lib_circ_dl",
        )


def _lib_settings(store, settings):
    with st.form("lib_settings"):
        loan_days = st.number_input(tr("Loan period (days)"), min_value=1, max_value=365,
                                    value=int(settings.get("loan_days") or 14))
        max_books = st.number_input(tr("Max books per member"), min_value=1, max_value=20,
                                    value=int(settings.get("max_books_per_member") or 3))
        fine = st.number_input(tr("Fine per day (₹)"), min_value=0.0, value=float(settings.get("fine_per_day") or 2.0),
                               step=0.5)
        renew = st.number_input(tr("Renewal limit"), min_value=0, max_value=10,
                                value=int(settings.get("renewal_limit") or 1))
        prefix = st.text_input(tr("Accession number prefix"),
                               value=settings.get("accession_prefix") or "")
        if st.form_submit_button(tr("💾 Save Progress"), type="primary"):
            store.save_library_settings({
                "loan_days": int(loan_days),
                "max_books_per_member": int(max_books),
                "fine_per_day": float(fine),
                "renewal_limit": int(renew),
                "currency": settings.get("currency") or "₹",
                "accession_prefix": prefix.strip(),
            })
            st.success(tr("Settings saved."))
            st.rerun()


def _lib_scanned_docs(store, user, can_edit=False):
    st.caption(tr("Scanned departmental registers and photos of old paper records. Faculty upload; everyone can view."))
    st.caption(tr("Link materials use almost no Supabase storage. Prefer Drive links for books, large PYQs and scanned registers."))
    if can_edit:
        u1, u2 = st.tabs([tr("File upload (uses Supabase space — keep small)"), tr("🔗 Google Drive / external link")])
        with u1:
            st.markdown(tr("Upload scanned register or photo"))
            with st.form("lib_doc_upload"):
                dtype = st.selectbox(tr("Document type"), LIBRARY_DOC_TYPES, key="lib_up_type")
                title = st.text_input(tr("Title / description"),
                                      placeholder=tr("e.g. Accession Register 2018–2022, pages 1–40"), key="lib_up_title")
                acc = st.text_input(tr("Related accession no. (optional)"), key="lib_up_acc")
                up = st.file_uploader(tr("Upload document"), type=LIBRARY_DOC_EXTS)
                st.caption(trf("Allowed: PDF, PNG, JPG · max {0} MB per file", MAX_LIBRARY_DOC_MB))
                if st.form_submit_button(tr("Upload document"), type="primary"):
                    if not up:
                        st.error("Choose a file.")
                    elif up.size > MAX_LIBRARY_DOC_MB * 1024 * 1024:
                        st.error(trf("'{0}' is larger than {1} MB and was skipped.", up.name, MAX_LIBRARY_DOC_MB))
                    else:
                        data = up.getvalue()
                        did = store.add_library_document(
                            {
                                "doc_type": dtype,
                                "title": (title or up.name).strip(),
                                "accession_no": (acc or "").strip(),
                            },
                            up.name,
                            data,
                            user_name=user.get("username") if user else "",
                        )
                        audit("library_doc_upload", user["username"] if user else "-", f"{store.dept}/{did}")
                        st.success(tr("Document uploaded."))
                        st.rerun()
        with u2:
            st.markdown(tr("Add scanned register by Google Drive link"))
            st.caption(tr("Paste a shareable Google Drive (or any) link. The file stays on Drive — only the link is stored here (saves Supabase space)."))
            with st.form("lib_doc_link"):
                dtype = st.selectbox(tr("Document type"), LIBRARY_DOC_TYPES, key="lib_link_type")
                title = st.text_input(tr("Title / description"), key="lib_link_title")
                acc = st.text_input(tr("Related accession no. (optional)"), key="lib_link_acc")
                url = st.text_input(tr("Shareable link (Google Drive, OneDrive, etc.)"),
                                    placeholder=tr("https://drive.google.com/file/d/..."), key="lib_link_url")
                if st.form_submit_button(tr("Add link"), type="primary"):
                    url = (url or "").strip()
                    if not (title or "").strip():
                        st.error(tr("Title / description") + " — required")
                    elif not (url.startswith("http://") or url.startswith("https://")):
                        st.error(tr("Please paste a valid http(s) link."))
                    else:
                        did = store.add_library_document_link(
                            {
                                "doc_type": dtype,
                                "title": title.strip(),
                                "accession_no": (acc or "").strip(),
                            },
                            url,
                            user_name=user.get("username") if user else "",
                        )
                        audit("library_doc_link", user["username"] if user else "-", f"{store.dept}/{did}")
                        st.success(tr("Link saved. Students will open it on Google Drive."))
                        st.rerun()

    docs = store.library_documents()
    if not docs:
        st.info(tr("No scanned registers uploaded yet."))
        return

    types = [tr("All types")] + sorted({d.get("doc_type") or "Other" for d in docs})
    filt = st.selectbox(tr("Filter by type"), types, key="lib_doc_filt")
    for d in docs:
        if filt != tr("All types") and (d.get("doc_type") or "Other") != filt:
            continue
        label = f"{d.get('doc_type') or 'Other'} — {d.get('title') or d.get('filename')}"
        if d.get("accession_no"):
            label += f" · {d.get('accession_no')}"
        with st.expander(label):
            st.caption(
                f"{tr('Uploaded by')}: {d.get('uploaded_by') or '—'} · "
                f"{str(d.get('uploaded_at') or '')[:16]} · "
                f"{d.get('filename')} ({(d.get('size') or 0) // 1024} KB)"
            )
            if d.get("external_url") or d.get("storage") == "external":
                st.info(tr("This item is stored on Google Drive (or another external site). Nothing large is kept in the college portal database."))
                st.link_button(tr("Open on Google Drive / external site"), d.get("external_url") or "#")
            else:
                link = store.library_document_link(d["id"])
                data = None
                if link:
                    st.markdown(f"[{tr('Open file')}]({link})")
                else:
                    data = store.read_library_document(d["id"])
                    if data:
                        mime = mimetypes.guess_type(d.get("filename") or "")[0] or "application/octet-stream"
                        st.download_button(
                            tr("View / download"),
                            data,
                            file_name=d.get("filename") or f"{d['id']}.bin",
                            mime=mime,
                            key=f"lib_doc_dl_{d['id']}",
                        )
                        ext = (Path(d.get("filename") or "").suffix or "").lower()
                        if ext in (".png", ".jpg", ".jpeg", ".webp"):
                            st.image(data, use_container_width=True)
            if can_edit:
                if st.button(tr("Delete document"), key=f"lib_doc_del_{d['id']}"):
                    store.delete_library_document(d["id"])
                    audit("library_doc_delete", user["username"] if user else "-", f"{store.dept}/{d['id']}")
                    st.success(tr("Document deleted."))
                    st.rerun()


def _lib_student_loans(store):
    stu = current_student(store.dept)
    if not stu:
        st.info(tr("Student loans (sign in with roll + PIN to see yours)"))
        return
    loans = store.member_active_loans("student", stu.get("roll") or "")
    if not loans:
        loans = store.member_active_loans("student", norm_roll(stu.get("roll") or ""))
    if not loans:
        st.success(tr("You have no books on loan."))
        return
    settings = store.library_settings()
    currency = settings.get("currency") or "₹"
    for i in loans:
        fine = store._fine_for_issue(i, settings)
        due = str(i.get("due_at") or "")[:10]
        st.markdown(
            f"**{i.get('title')}** (`{i.get('accession_no')}`)  \n"
            f"{tr('Issued on')}: {str(i.get('issued_at') or '')[:16]} · {tr('Due on')}: {due}  \n"
            f"{tr('Fine amount')}: {currency}{fine:.2f}"
        )


# ======================================================================
# VIEWS/ANALYTICS — Performance analytics dashboard (finalised evaluations only).
# ======================================================================
GRADES = [g for _, g, _ in GRADE_SCALE]


def _results_frame(subs):
    rows = []
    for s in subs:
        if s["status"] != "finalized":
            continue
        t = totals(s)
        rows.append({
            "Submission": s["submission_id"], "Roll": s["roll_no"], "Student": s["student_name"],
            "Marks": t["obtained"], "Max": t["max"], "Percent": t["percent"], "Grade": t["grade"],
            "Result": "PASS" if t["passed"] else "FAIL", "Date": s["timestamp"][:10], "Test": s.get("test_title") or "—",
        })
    return pd.DataFrame(rows)


def _question_frame(subs):
    rows = []
    for s in subs:
        if s["status"] != "finalized":
            continue
        for q in s["paper"]:
            got = max(0.0, min(float(s["marks"].get(str(q["id"]), 0) or 0), float(q["max_marks"])))
            rows.append({"Q": f"Q{q['number']}", "Type": q["type"], "pct": got / float(q["max_marks"]) * 100})
    return pd.DataFrame(rows)


def _kpis(df, total_subs):
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(tr("Submissions"), total_subs)
    c2.metric(tr("Evaluated"), len(df))
    c3.metric(tr("Average"), f"{df['Percent'].mean():.1f}%")
    c4.metric(tr("Highest"), f"{df['Percent'].max():.1f}%")
    c5.metric(tr("Pass rate"), f"{(df['Result'] == 'PASS').mean() * 100:.0f}%")


def _co_attainment_tab(store, subs):
    st.markdown(tr("##### 🎯 Course Outcome (CO) attainment"))
    st.caption(tr("Tag each question with its Course Outcome(s), for example CO1 or CO2, in the Question Creator. A student meets the target for a CO when they score at least the target % of the marks on the questions tagged with that CO; the CO level follows the share of students who meet the target."))
    c1, c2, c3, c4 = st.columns(4)
    target = c1.number_input(tr("Target score per student (%)"), 0.0, 100.0, 50.0, 5.0, key="co_target")
    cut1 = c2.number_input(tr("Level 1 when students meeting target ≥ (%)"), 0.0, 100.0, CO_DEFAULT_CUTS[0], 5.0, key="co_cut1")
    cut2 = c3.number_input(tr("Level 2 when ≥ (%)"), 0.0, 100.0, CO_DEFAULT_CUTS[1], 5.0, key="co_cut2")
    cut3 = c4.number_input(tr("Level 3 when ≥ (%)"), 0.0, 100.0, CO_DEFAULT_CUTS[2], 5.0, key="co_cut3")
    rows, tagged, total = compute_co_attainment(subs, store.questions(), target, (cut1, cut2, cut3))
    st.metric(tr("Questions tagged with a CO"), f"{tagged} / {total}")
    if not rows:
        st.info(tr("No CO-tagged questions in the finalised submissions yet. Add Course Outcome(s) to your questions in the Question Creator."))
        return
    df = pd.DataFrame(rows)
    show_df(df)
    st.bar_chart(df.set_index("CO")["% meeting target"], color="#00e5ff")
    st.caption(tr("Level 3 = highest attainment, Level 0 = target not reached by the minimum share of students."))
    st.download_button(tr("📥 Download CO attainment (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"{store.slug}_co_attainment.csv", mime="text/csv")


def _department_view(store):
    subs = store.submissions()
    if not subs:
        st.info(tr("No submissions in this department yet."))
        return
    df_all = _results_frame(subs)
    titles = {}
    for s in subs:
        titles[s.get("test_id") or "-"] = s.get("test_title") or "—"
    if len(titles) > 1:
        tsel = st.selectbox(tr("Test"), ["all"] + list(titles), key=f"an_test_{lang()}",
                            format_func=lambda i: tr("All tests") if i == "all" else titles[i])
        if tsel != "all":
            subs = [s for s in subs if (s.get("test_id") or "-") == tsel]
    df = _results_frame(subs)
    st.markdown(tr("##### 🧭 Evaluation progress"))
    done = len(df)
    st.progress(done / len(subs), text=trf("{0} of {1} submissions finalised", done, len(subs)))
    if df.empty:
        st.info(tr("Analytics appear once at least one evaluation is finalised."))
        return
    _kpis(df, len(subs))

    t_dist, t_q, t_students, t_cmp, t_co = st.tabs([tr("📈 Score Distribution"), tr("🧩 Question Analysis"), tr("🏅 Student Records"), tr("📉 Test Comparison"), tr("🎯 CO Attainment")])
    with t_co:
        _co_attainment_tab(store, subs)
    with t_cmp:
        if df_all["Test"].nunique() < 2:
            st.info(tr("Comparison appears once two or more tests have finalised results."))
        else:
            cmp_df = df_all.groupby("Test", sort=False).agg(avg=("Percent", "mean"), first=("Date", "min"), students=("Roll", "count")).sort_values("first")
            st.markdown(tr("**Average score per test (%)**"))
            st.bar_chart(cmp_df["avg"].round(1), color="#ffd400")
            show_df(cmp_df.reset_index().rename(columns={"avg": "Avg %", "first": "Date", "students": "Students"}).round({"Avg %": 1}))
    with t_dist:
        bins = list(range(0, 101, 10))
        labels = [f"{b}-{b + 10}" for b in bins[:-1]]
        hist = pd.cut(df["Percent"], bins=bins, labels=labels, include_lowest=True, right=False)
        hist = hist.fillna(labels[-1]).value_counts().reindex(labels, fill_value=0)
        st.markdown(tr("**Score distribution (% bands)**"))
        st.bar_chart(hist, color="#ff2e97")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown(tr("**Grade distribution**"))
            st.bar_chart(df["Grade"].value_counts().reindex(GRADES, fill_value=0), color="#00e5ff")
        with c2:
            st.markdown(tr("**Submissions per day**"))
            st.line_chart(pd.to_datetime(df["Date"]).value_counts().sort_index(), color="#ffd400")
        st.caption(trf("Median {0:.1f}% · Std. deviation {1:.1f} · Lowest {2:.1f}%", df['Percent'].median(), df['Percent'].std(ddof=0), df['Percent'].min()))
    with t_q:
        qdf = _question_frame(subs)
        avg = qdf.groupby("Q", sort=False)["pct"].mean().round(1)
        st.markdown(tr("**Average score per question (%)** — low bars flag difficult or poorly-taught topics"))
        st.bar_chart(avg, color="#7b2ff7")
        weak = avg[avg < 50]
        if len(weak):
            st.warning("Questions averaging below 50%: " + ", ".join(f"{q} ({v:.0f}%)" for q, v in weak.items()))
        by_type = qdf.groupby("Type")["pct"].mean().round(1)
        st.markdown(tr("**Average by question type (%)**"))
        st.bar_chart(by_type, color="#00ff9d")
    with t_students:
        c1, c2 = st.columns(2)
        c1.markdown(tr("**🏆 Top performers**"))
        show_df(df.nlargest(5, "Percent")[["Roll", "Student", "Percent", "Grade"]], c1)
        c2.markdown(tr("**🚨 Needs attention (below pass mark)**"))
        low = df[df["Percent"] < PASS_PERCENT].sort_values("Percent")[["Roll", "Student", "Percent", "Grade"]]
        if len(low):
            show_df(low, c2)
        else:
            c2.success(tr("Everyone has passed 🎉"))
        st.markdown(tr("**All finalised results**"))
        show_df(df.sort_values("Percent", ascending=False))
        st.download_button(tr("📥 Download results (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{store.slug}_results.csv", mime="text/csv")


def _all_departments_view():
    rows = []
    for dept in DEPARTMENTS:
        subs = DeptStore(dept).submissions()
        df = _results_frame(subs)
        rows.append({
            "Department": dept, "Submissions": len(subs), "Finalised": len(df),
            "Progress %": round(len(df) / len(subs) * 100) if subs else 0,
            "Avg %": round(df["Percent"].mean(), 1) if len(df) else None,
            "Pass rate %": round((df["Result"] == "PASS").mean() * 100) if len(df) else None,
        })
    summary = pd.DataFrame(rows)
    st.markdown(tr("**Departmental progress summary**"))
    show_df(summary)
    if summary["Avg %"].notna().any():
        st.markdown(tr("**Average score by department (%)**"))
        st.bar_chart(summary.set_index("Department")["Avg %"].dropna(), color="#ff2e97")
        st.markdown(tr("**Evaluation progress by department (%)**"))
        st.bar_chart(summary.set_index("Department")["Progress %"], color="#00e5ff")


def render_analytics(store, user):
    banner(tr("📊 Performance Analytics"), tr("Scores, distributions and progress — restricted to faculty"))
    if user["role"] == "admin":
        t1, t2 = st.tabs([f"🏛️ {dname(store.dept)}", tr("🌐 All Departments")])
        with t1:
            _department_view(store)
        with t2:
            _all_departments_view()
    else:
        _department_view(store)


# ======================================================================
# VIEWS/QUALITY — Structured feedback survey and NAAC evidence summary (IQAC / AQAR / SSR support).
# ======================================================================
SURVEY_RESPONDENTS = ["Student", "Alumnus / Alumna", "Teacher", "Parent", "Employer"]
SURVEY_SCALE = {1: "Strongly disagree", 2: "Disagree", 3: "Neutral", 4: "Agree", 5: "Strongly agree"}
SURVEY_ITEMS = [
    ("Curriculum", [
        ("cur1", "The syllabus is relevant to current needs and real-life applications of the subject."),
        ("cur2", "What I am expected to learn (course outcomes) is explained clearly at the start."),
    ]),
    ("Teaching & learning", [
        ("tl1", "Teachers explain concepts clearly and complete the syllabus on time."),
        ("tl2", "Teachers use ICT tools, practicals and real-life examples to teach."),
        ("tl3", "Teachers are approachable and give timely guidance and mentoring."),
    ]),
    ("Evaluation", [
        ("ev1", "Tests and assessments are fair and match what was taught."),
        ("ev2", "Marks, remarks and feedback are given on time and are transparent."),
    ]),
    ("Learning resources", [
        ("lr1", "Study materials provided by the department are adequate and easy to find."),
        ("lr2", "Library books and resources are adequate and well managed."),
        ("lr3", "Laboratory, classroom and computing facilities support my learning."),
    ]),
    ("Support & environment", [
        ("se1", "The department is supportive and inclusive, and complaints are handled fairly."),
        ("se2", "I am encouraged to take part in co-curricular and skill-building activities."),
    ]),
    ("Overall", [
        ("ov1", "Overall, I am satisfied with the quality of education in this department."),
    ]),
]


def survey_stats(docs):
    """docs = [(key, response)] -> rows [Category, Statement, Responses, Average (1-5), Agree %]."""
    rows = []
    for cat, items in SURVEY_ITEMS:
        for iid, text in items:
            vals = [int(r["ratings"][iid]) for _, r in docs if iid in (r.get("ratings") or {})]
            if vals:
                rows.append([cat, text, len(vals), round(sum(vals) / len(vals), 2),
                             round(sum(v >= 4 for v in vals) / len(vals) * 100, 1)])
    return rows


def render_survey(store, user):
    banner(tr("📋 Feedback Survey"), trf("{0} — structured, anonymous feedback on curriculum, teaching, evaluation and resources", store.dept))
    if can_manage(user, store.dept):
        t_form, t_res = st.tabs([tr("📝 Give Feedback"), tr("📊 Results & Action Taken")])
        with t_form:
            _survey_form(store)
        with t_res:
            _survey_results(store, user)
    else:
        _survey_form(store)


def _survey_form(store):
    done_key = f"fb_done_{store.slug}"
    if ss.get(done_key):
        st.success(tr("Thank you! Your feedback has been recorded anonymously."))
        if st.button(tr("Submit another response"), key="fb_again"):
            ss[done_key] = False
            ss["fb_ver"] = ss.get("fb_ver", 0) + 1
            st.rerun()
        return
    ver = ss.setdefault("fb_ver", 0)
    st.caption(tr("Your answers are anonymous: no name or roll number is stored. Rate each statement from 1 (strongly disagree) to 5 (strongly agree)."))
    st.caption(" · ".join(f"{n} = {tr(label)}" for n, label in SURVEY_SCALE.items()))
    with st.form(f"fb_form_{store.slug}_{ver}"):
        c1, c2 = st.columns(2)
        who = c1.selectbox(tr("You are a"), SURVEY_RESPONDENTS, format_func=tr)
        programme = c2.text_input(tr("Programme / semester (optional)"), max_chars=60)
        answers = {}
        for cat, items in SURVEY_ITEMS:
            st.markdown(f"**{tr(cat)}**")
            for iid, text in items:
                answers[iid] = st.radio(tr(text), [1, 2, 3, 4, 5], index=None, horizontal=True, key=f"fb_{ver}_{iid}")
        liked = st.text_area(tr("What do you like most about the department?"), max_chars=500)
        improve = st.text_area(tr("What should be improved?"), max_chars=500)
        send = st.form_submit_button(tr("📨 Submit feedback"), type="primary", **STRETCH)
    if send:
        missing = [i for i, v in answers.items() if v is None]
        if missing:
            st.error(trf("Please rate all {0} statements ({1} still unanswered).", len(answers), len(missing)))
            return
        store.add_feedback({"respondent": who, "programme": _clean_text(programme, 60),
                            "ratings": {i: int(v) for i, v in answers.items()},
                            "liked": _clean_text(liked, 500), "improve": _clean_text(improve, 500),
                            "created": now_str()})
        ss[done_key] = True
        st.rerun()


def _survey_results(store, user):
    docs = store.feedback_responses()
    if not docs:
        st.info(tr("No feedback responses yet."))
    else:
        rows = survey_stats(docs)
        df = pd.DataFrame(rows, columns=["Category", "Statement", "Responses", "Average (1-5)", "Agree %"])
        ov = df[df["Category"] == "Overall"]
        c1, c2, c3 = st.columns(3)
        c1.metric(tr("Responses"), len(docs))
        if len(ov):
            c2.metric(tr("Overall satisfaction (average of 5)"), f"{ov['Average (1-5)'].iloc[0]:.2f}")
            c3.metric(tr("Overall satisfied (4–5)"), f"{ov['Agree %'].iloc[0]:.0f}%")
        who = pd.Series([r.get("respondent", "—") for _, r in docs]).value_counts()
        st.markdown(tr("**Responses by respondent type**"))
        st.bar_chart(who, color="#7b2ff7")
        st.markdown(tr("**Average rating by area (1–5)**"))
        st.bar_chart(df.groupby("Category", sort=False)["Average (1-5)"].mean().round(2), color="#00e5ff")
        shown = df.copy()
        shown["Category"] = shown["Category"].map(tr)
        shown["Statement"] = shown["Statement"].map(tr)
        show_df(shown)
        flat = []
        for key, r in sorted(docs, key=lambda kv: kv[0]):
            row = {"Date": r.get("created", ""), "Respondent": r.get("respondent", ""), "Programme": r.get("programme", "")}
            row.update({iid: (r.get("ratings") or {}).get(iid, "") for _, items in SURVEY_ITEMS for iid, _ in items})
            row["Liked"], row["Improve"] = r.get("liked", ""), r.get("improve", "")
            flat.append(row)
        st.download_button(tr("📥 Download all responses (CSV)"), pd.DataFrame(flat).to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{store.slug}_feedback.csv", mime="text/csv")
        with st.expander(tr("💬 Comments")):
            any_comment = False
            for key, r in docs:
                if r.get("liked") or r.get("improve"):
                    any_comment = True
                    st.markdown(f"**{r.get('created', '')[:10]} · {tr(r.get('respondent', ''))}**")
                    if r.get("liked"):
                        st.markdown(f"👍 {r['liked']}")
                    if r.get("improve"):
                        st.markdown(f"🔧 {r['improve']}")
            if not any_comment:
                st.caption(tr("No written comments yet."))
        with st.expander(tr("🗑️ Remove a response (spam or test entries)")):
            labels = {f"{r.get('created', '')} · {r.get('respondent', '')}": k for k, r in docs[:100]}
            pick = st.selectbox(tr("Select response"), list(labels), key="fb_del_pick")
            sure = st.checkbox(tr("Confirm deletion"), key="fb_del_ok")
            if st.button(tr("🗑️ Delete"), key="fb_del_btn") and sure:
                store.delete_feedback(labels[pick])
                st.rerun()
    st.markdown(tr("##### ✅ Action taken on feedback"))
    st.caption(tr("Record what the department did in response to the feedback. NAAC asks for the action-taken report."))
    notes = store.feedback_actions()
    for n in reversed(notes):
        st.markdown(f"- **{n.get('date', '')}** — {n.get('note', '')} _({n.get('by', '')})_")
    with st.form("fb_action_form", clear_on_submit=True):
        note = st.text_area(tr("Add an action-taken note"), max_chars=500)
        if st.form_submit_button(tr("💾 Save note"), **STRETCH) and note.strip():
            notes.append({"date": now_str()[:10], "note": _clean_text(note, 500), "by": user["username"]})
            store.save_feedback_actions(notes)
            st.rerun()


# ---------------------------------------------------------------- NAAC evidence
def _academic_years(n=6):
    d = now()
    start = d.year if d.month >= 7 else d.year - 1
    return [f"{y}-{str(y + 1)[-2:]}" for y in range(start, start - n, -1)] + ["all"]


def _year_bounds(label):
    if label == "all":
        return "0000-00-00", "9999-12-31"
    y = int(label[:4])
    return f"{y}-07-01", f"{y + 1}-06-30"


def build_naac_evidence(store, year_label):
    """Collect evidence from the portal's own records for one academic year (July-June).
    -> {"year", "dept", "sections": [{"title", "kpis": [(label, value)], "tables": [(name, headers, rows)]}]}"""
    from collections import Counter
    lo, hi = _year_bounds(year_label)
    in_year = lambda ts: bool(ts) and lo <= str(ts)[:10] <= hi
    sections = []

    # ---- 1. assessments and evaluation
    subs = [x for x in store.submissions() if in_year(x.get("timestamp"))]
    fin = [x for x in subs if x.get("status") == "finalized"]
    tot = [totals(x) for x in fin]
    avg = sum(t["percent"] for t in tot) / len(tot) if tot else 0.0
    pass_pct = sum(t["passed"] for t in tot) / len(tot) * 100 if tot else 0.0
    by_test = {}
    for x in fin:
        by_test.setdefault((x.get("test_id") or "-", x.get("test_title") or "—"), []).append(x)
    test_rows = []
    for (_, title), lst in sorted(by_test.items(), key=lambda kv: min(v["timestamp"] for v in kv[1])):
        tl = [totals(v) for v in lst]
        test_rows.append([title, min(v["timestamp"] for v in lst)[:10], len({norm_roll(v.get("roll_no", "")) for v in lst}),
                          round(sum(t["percent"] for t in tl) / len(tl), 1), round(sum(t["passed"] for t in tl) / len(tl) * 100, 1)])
    grade_counts = Counter(t["grade"] for t in tot)
    sections.append({
        "title": "1. Online assessments and evaluation",
        "kpis": [("Tests held", len({x.get("test_id") or "-" for x in subs})), ("Submissions", len(subs)),
                 ("Students assessed", len({norm_roll(x.get("roll_no", "")) for x in subs})), ("Evaluated and finalised", len(fin)),
                 ("Average score %", round(avg, 1)), ("Pass %", round(pass_pct, 1))],
        "tables": [("Test-wise results", ["Test", "First submission", "Students", "Average %", "Pass %"], test_rows),
                   ("Grade distribution", ["Grade", "Students"], [[g, grade_counts.get(g, 0)] for g in GRADES])],
    })

    # ---- 2. question bank and course outcomes
    qs = store.questions()
    by_type = Counter(q["type"] for q in qs)
    cos = sorted({t for q in qs for t in co_tags(q)}, key=natural_key)
    co_rows_d, tagged, total_q = compute_co_attainment(fin, qs)
    co_headers = ["CO", "Questions", "Students", "Avg %", "Students meeting target", "% meeting target", "Attainment level"]
    sections.append({
        "title": "2. Question bank and Course Outcome (CO) attainment",
        "kpis": [("Questions in bank", len(qs)), ("Tagged with a CO", sum(bool(co_tags(q)) for q in qs)), ("Distinct COs", len(cos)),
                 ("MCQ / Short / Long / Code", " / ".join(str(by_type.get(t, 0)) for t in ("mcq", "short", "long", "code")))],
        "tables": [("CO attainment (target 50% of CO marks; level 1 / 2 / 3 at 50 / 60 / 70% of students meeting it)",
                    co_headers, [[r[h] for h in co_headers] for r in co_rows_d])],
    })

    # ---- 3. study materials
    mats = store.materials()
    cat_counts = Counter(m.get("category", "—") for m in mats)
    sections.append({
        "title": "3. Study materials repository",
        "kpis": [("Items in repository", len(mats)), (f"Added in {year_label}" if year_label != "all" else "Added (all time)",
                                                       sum(in_year(m.get("uploaded_at")) for m in mats))],
        "tables": [("Items by folder", ["Folder", "Items"], [[k, v] for k, v in sorted(cat_counts.items())])],
    })

    # ---- 4. library
    cat = [b for b in store.library_catalogue() if b.get("status") != "withdrawn"]
    issues = store.library_issues()
    iss_y = [i for i in issues if in_year(i.get("issued_at"))]
    active = [i for i in issues if i.get("status") == "issued"]
    overdue = 0
    for i in active:
        due = parse_dt(i.get("due_at"))
        if due is not None and due < now():
            overdue += 1
    title_of = {b.get("id"): b.get("title", "") for b in store.library_catalogue()}
    top = Counter(title_of.get(i.get("book_id"), "—") for i in iss_y).most_common(10)
    mtypes = Counter(i.get("member_type", "—") for i in iss_y)
    sections.append({
        "title": "4. Department library",
        "kpis": [("Titles", len(cat)), ("Copies", sum(int(b.get("copies_total") or 1) for b in cat)),
                 ("Titles with a digital copy", sum(bool(b.get("linked_material_id")) for b in cat)),
                 ("Scanned registers / documents", len(store.library_documents())),
                 ("Books issued in the period", len(iss_y)), ("Currently on loan", len(active)), ("Overdue now", overdue),
                 ("Fines charged (Rs.)", round(sum(float(i.get("fine_amount") or 0) for i in iss_y if i.get("status") != "issued"), 2)),
                 ("Fines collected (Rs.)", round(sum(float(i.get("fine_paid") or 0) for i in iss_y), 2))],
        "tables": [("Issues by member type", ["Member type", "Issues"], [[k, v] for k, v in sorted(mtypes.items())]),
                   ("Most issued titles", ["Title", "Issues"], [[t, n] for t, n in top])],
    })

    # ---- 5. feedback
    docs = [(k, r) for k, r in store.feedback_responses() if in_year(r.get("created"))]
    fb_rows = survey_stats(docs)
    ov = [r for r in fb_rows if r[0] == "Overall"]
    who = Counter(r.get("respondent", "—") for _, r in docs)
    notes = [n for n in store.feedback_actions() if in_year(n.get("date"))]
    sections.append({
        "title": "5. Stakeholder feedback and action taken",
        "kpis": [("Responses", len(docs)), ("Overall satisfaction (of 5)", ov[0][3] if ov else "—"),
                 ("Overall satisfied % (4-5)", ov[0][4] if ov else "—"), ("Action-taken notes", len(notes))],
        "tables": [("Responses by respondent type", ["Respondent", "Responses"], [[k, v] for k, v in sorted(who.items())]),
                   ("Statement-wise results", ["Category", "Statement", "Responses", "Average (1-5)", "Agree %"], fb_rows),
                   ("Action taken", ["Date", "Action", "Recorded by"], [[n.get("date", ""), n.get("note", ""), n.get("by", "")] for n in notes])],
    })
    # ---- 6. Evidence Locker (documents)
    items = [e for e in (store.evidence_items() if hasattr(store, "evidence_items") else []) if year_label == "all" or e.get("year") == year_label]
    all_tags = evidence_tags(getattr(store, "b", None))
    tag_counts = Counter(t for e in items for t in (e.get("tags") or []))
    covered = [t for t in all_tags if tag_counts.get(t)]
    type_counts = Counter(e.get("doc_type") or "Other" for e in items)
    sections.append({
        "title": "6. Evidence Locker (documents)",
        "kpis": [("Documents filed", len(items)), ("Files stored", sum(len(e.get("files", [])) for e in items)),
                 ("Tags with evidence", len(covered)), ("Tags still empty", len(all_tags) - len(covered))],
        "tables": [("Items by tag", ["Tag", "Items"], [[t, tag_counts.get(t, 0)] for t in all_tags]),
                   ("Items by document type", ["Type", "Items"], [[k, v] for k, v in sorted(type_counts.items())])],
    })
    return {"year": year_label, "dept": store.dept, "sections": sections}


NAAC_FIT = [
    ["All attributes", "Section 6 (documents in the Evidence Locker, tagged by attribute and year); download the locker ZIP as the supporting-documents folder."],
    ["Learning & Teaching", "Section 1 (online assessments, results, grade distribution) and Section 3 (study materials)."],
    ["Student Outcomes", "Section 1 (pass %, score distribution) and Section 2 (CO attainment)."],
    ["Infrastructure", "Section 4 (library holdings, circulation, digital copies, scanned registers)."],
    ["Governance & Administration", "Section 5 (stakeholder feedback and the action taken) and the audit log in the Admin Console."],
    ["Curriculum Design", "Section 3 (syllabus repository) and the curriculum items of the feedback survey."],
]


def evidence_csv_zip(ev):
    """All evidence tables as CSV files inside one ZIP (no student names or roll numbers)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        kp = [["Section", "Indicator", "Value"]]
        for sec in ev["sections"]:
            kp += [[sec["title"], k, v] for k, v in sec["kpis"]]
        z.writestr("00_summary.csv", pd.DataFrame(kp[1:], columns=kp[0]).to_csv(index=False))
        n = 1
        for sec in ev["sections"]:
            for name, headers, rows in sec["tables"]:
                if rows:
                    safe = re.sub(r"[^A-Za-z0-9]+", "_", name)[:40].strip("_")
                    z.writestr(f"{n:02d}_{safe}.csv", pd.DataFrame(rows, columns=headers).to_csv(index=False))
                    n += 1
    return buf.getvalue()


def build_evidence_pdf(ev):
    """NAAC evidence summary as a PDF (bytes)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether

    font, unicode_ok = _register_font()

    def clean(text):
        text = str(text if text is not None else "")
        if not unicode_ok:
            text = text.encode("latin-1", "replace").decode("latin-1")
        return escape(text)

    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName=font, fontSize=17, leading=21, textColor=navy, alignment=1)
    sub_t = ParagraphStyle("s", fontName=font, fontSize=10.5, leading=14, textColor=violet, alignment=1)
    h2 = ParagraphStyle("h2", fontName=font, fontSize=12, leading=15, textColor=violet, spaceBefore=10, spaceAfter=3)
    h3 = ParagraphStyle("h3", fontName=font, fontSize=9.5, leading=12, textColor=navy, spaceBefore=6, spaceAfter=2)
    body = ParagraphStyle("b", fontName=font, fontSize=8.5, leading=11.5)
    small = ParagraphStyle("sm", fontName=font, fontSize=7.8, leading=10, textColor=colors.HexColor("#555555"))
    W = A4[0] - 30 * mm

    def tbl(headers, rows, widths=None, head_bg=violet):
        data = [[Paragraph(f"<b>{clean(h)}</b>", ParagraphStyle("th", parent=body, textColor=colors.white)) for h in headers]]
        data += [[Paragraph(clean(c), body) for c in r] for r in rows]
        n = len(headers)
        if not widths:       # column widths follow the longest text in each column
            wts = [min(max(len(str(headers[i])) * 0.8, *(len(str(r[i])) for r in rows), 11), 60) for i in range(n)]
            widths = [W * w / sum(wts) for w in wts]
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), head_bg), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f0ff")]),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        return t

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"NAAC evidence summary - {ev['dept']} - {ev['year']}", author=INSTITUTION_NAME)
    period = "all records" if ev["year"] == "all" else f"academic year {ev['year']} (July-June)"
    story = [Paragraph(clean(INSTITUTION_NAME), title), Paragraph(f"Department of {clean(ev['dept'])}", sub_t),
             Spacer(1, 3 * mm), Paragraph("NAAC EVIDENCE SUMMARY", ParagraphStyle("t2", parent=title, fontSize=14)),
             Paragraph(clean(period), sub_t), Spacer(1, 2 * mm),
             Paragraph("Compiled automatically from the records held in the ACADEMIA portal (assessments, question bank, study materials, "
                       "library and feedback). It supports the IQAC, AQAR and SSR documentation; verify the figures against source records "
                       "before submission. No student names or roll numbers appear in this summary.", small)]
    for sec in ev["sections"]:
        block = [Paragraph(clean(sec["title"]), h2)]
        k = sec["kpis"]
        for i in range(0, len(k), 3):
            chunk = k[i:i + 3]
            cells = [[Paragraph(f"<b>{clean(v)}</b>", ParagraphStyle("kv", parent=body, fontSize=11, textColor=violet)), Paragraph(clean(lab), small)]
                     for lab, v in chunk]
            while len(cells) < 3:
                cells.append([Paragraph("", small)])
            row = Table([cells], colWidths=[W / 3] * 3)
            row.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")), ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")),
                                     ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#faf7ff"))]))
            block.append(row)
        story.append(KeepTogether(block[:2]))
        story += block[2:]
        for name, headers, rows in sec["tables"]:
            if rows:
                story += [Paragraph(clean(name), h3), tbl(headers, rows)]
            else:
                story += [Paragraph(clean(name), h3), Paragraph("No records for this period.", small)]
    story += [Paragraph("Where this evidence fits (draft NAAC attributes)", h2),
              tbl(["Attribute", "Use these sections"], NAAC_FIT, [W * 0.3, W * 0.7]),
              Spacer(1, 2 * mm),
              Paragraph(f"Generated on {now_str()} by ACADEMIA. Attribute names follow the draft Binary Accreditation framework and may change in the final NAAC manual.", small)]
    doc.build(story)
    return buf.getvalue()


def render_naac_evidence(store, user):
    banner(tr("📑 NAAC Evidence"), tr("Ready summaries of assessment, outcome, library, material and feedback records — for IQAC, AQAR and the SSR"))
    st.info(tr("This page only collects what the portal already holds. It supports your documentation but does not replace institution-wide data, and it does not calculate any NAAC score."))
    ysel = st.selectbox(tr("Academic year (July–June)"), _academic_years(), key="naac_year",
                        format_func=lambda y: tr("All records") if y == "all" else y)
    ev = build_naac_evidence(store, ysel)
    for sec in ev["sections"]:
        st.markdown(f"#### {tr(sec['title'])}")
        kp = sec["kpis"]
        for i in range(0, len(kp), 4):
            cols = st.columns(4)
            for col, (label, value) in zip(cols, kp[i:i + 4]):
                col.metric(tr(label), value)
        for name, headers, rows in sec["tables"]:
            if rows:
                with st.expander(tr(name)):
                    show_df(pd.DataFrame(rows, columns=headers))
    with st.expander(tr("🧭 Where this evidence fits (draft NAAC attributes)")):
        show_df(pd.DataFrame(NAAC_FIT, columns=["Attribute", "Use these sections"]))
        st.caption(tr("Attribute names follow the draft Binary Accreditation framework; confirm them against the final NAAC manual."))
    c1, c2 = st.columns(2)
    try:
        c1.download_button(tr("📄 Download evidence summary (PDF)"), build_evidence_pdf(ev),
                           file_name=f"NAAC_evidence_{store.slug}_{ysel}.pdf", mime="application/pdf", **STRETCH)
    except Exception as exc:
        c1.warning(trf("PDF could not be built: {0}", exc))
    c2.download_button(tr("🗂️ Download all tables (CSV in a ZIP)"), evidence_csv_zip(ev),
                       file_name=f"NAAC_evidence_{store.slug}_{ysel}.zip", mime="application/zip", **STRETCH)


# ======================================================================
# VIEWS/EVIDENCE — Evidence Locker: one tagged document store per department (IQAC / AQAR / SSR support).
# ======================================================================
EVIDENCE_TAGS_KEY = "settings/evidence_tags"
EVIDENCE_TAGS_DEFAULT = [         # follow the draft NAAC attributes; the administrator can edit the list
    "Curriculum Design", "Faculty Resources", "Infrastructure", "Financial Resources & Management", "Learning & Teaching",
    "Extended Curricular Engagement", "Governance & Administration", "Student Outcomes", "Research & Innovation Outcomes",
    "Sustainability & Green Initiatives", "Uniqueness / Best Practice", "General / Other",
]
EVIDENCE_TYPES = ["Minutes / resolution", "Circular / notice", "Event / activity report", "Certificate / award", "Photographs",
                  "Data sheet / statistics", "Policy / MoU", "Feedback / survey analysis", "Publication / research", "Other"]
EVIDENCE_EXTS = MATERIAL_EXTS + ["csv"]
EVIDENCE_MAX_MB = 25
EVIDENCE_MAX_FILES = 10
EVIDENCE_EXPORT_MAX_MB = 150


def evidence_tags(b=None):
    """The tag list shared by all departments (default: the draft NAAC attributes)."""
    d = (b if b is not None else backend()).get(EVIDENCE_TAGS_KEY, None)
    tags = [str(t).strip() for t in d.get("tags", []) if str(t).strip()] if isinstance(d, dict) else []
    return list(dict.fromkeys(tags)) or list(EVIDENCE_TAGS_DEFAULT)


def save_evidence_tags(tags, b=None):
    clean = list(dict.fromkeys(_clean_text(t, 80) for t in tags if str(t).strip()))
    (b if b is not None else backend()).put(EVIDENCE_TAGS_KEY, {"tags": clean or list(EVIDENCE_TAGS_DEFAULT)})


EVIDENCE_OCR_EXTS = ("pdf", "png", "jpg", "jpeg")

_HANDWRITING_OCR_PROMPT = (
    "Transcribe all handwritten and printed text from this official document or resolution verbatim. "
    "Preserve headings, resolution numbers, dates, signatures/names, and any Bengali or English text accurately. "
    "Mark genuinely illegible words as [illegible] without guessing. Return plain text only, with no markdown fences."
)


def _vision_ocr_png_bytes(png_bytes):
    """Transcribe a PNG page image using OpenRouter Vision or Gemini Vision when configured."""
    import base64
    b64 = base64.b64encode(png_bytes).decode("ascii")

    or_key = (_secret("OPENROUTER_API_KEY") or "").strip()
    if or_key:
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "X-Title": "Academia Evidence OCR",
        }
        configured_v = _secret("OPENROUTER_VISION_MODEL")
        v_models = ([str(configured_v)] if configured_v else []) + [
            m for m in OPENROUTER_FREE_VISION_MODELS if m != str(configured_v)
        ]
        for model in v_models:
            payload = {
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _HANDWRITING_OCR_PROMPT},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }
                ],
            }
            try:
                r = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=60,
                )
                if r.status_code == 200:
                    choices = r.json().get("choices") or []
                    txt = (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
                    if txt:
                        return txt
            except Exception:
                continue

    gem_key = (_secret("GEMINI_API_KEY") or "").strip()
    if gem_key:
        configured = _secret("GEMINI_MODEL")
        models = ([str(configured)] if configured else []) + [
            m for m in GEMINI_FALLBACK_MODELS if m != str(configured)
        ]
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": _HANDWRITING_OCR_PROMPT},
                        {"inline_data": {"mime_type": "image/png", "data": b64}},
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.1},
        }
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                r = requests.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": gem_key},
                    json=payload,
                    timeout=45,
                )
                if r.status_code == 200:
                    parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    txt = "".join(p.get("text", "") for p in parts).strip()
                    if txt:
                        return txt
            except Exception:
                continue

    return ""


def _extract_evidence_ocr(file_pairs):
    """Extract searchable text from uploaded evidence files using Vision OCR (if keyed) with Tesseract fallback."""
    from PIL import Image, ImageOps
    chunks = []
    use_vision = _has_ai_key()

    for name, data in file_pairs:
        ext = Path(name).suffix.lower().lstrip(".")
        extracted = ""
        try:
            if ext in EVIDENCE_OCR_EXTS:
                if use_vision:
                    page_pngs = []
                    if ext == "pdf":
                        import fitz
                        pdf = fitz.open(stream=data, filetype="pdf")
                        for page in pdf[:12]:
                            pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
                            page_pngs.append(pix.tobytes("png"))
                    else:
                        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
                        buf = io.BytesIO()
                        img.save(buf, format="PNG")
                        page_pngs.append(buf.getvalue())

                    vision_pages = []
                    for idx, png_bytes in enumerate(page_pngs, start=1):
                        v_txt = _vision_ocr_png_bytes(png_bytes)
                        if v_txt:
                            prefix = f"[Page {idx}]\n" if len(page_pngs) > 1 else ""
                            vision_pages.append(prefix + v_txt)
                    if vision_pages:
                        extracted = "\n\n".join(vision_pages)

                if not extracted.strip():
                    extracted, _ = _extract_question_paper(data, name)
            elif ext in ("txt", "md", "csv"):
                extracted = data.decode("utf-8", errors="ignore")
            elif ext in ("docx", "pptx", "xlsx"):
                extracted = _office_text(data, ext)
        except Exception:
            extracted = ""

        cleaned = re.sub(r"[ \t]+", " ", (extracted or "").replace("\r", "\n")).strip()
        if cleaned:
            chunks.append(f"[{name}]\n{cleaned}")
    return "\n\n".join(chunks)[:100000]


def _evidence_match_snippet(e, query, width=240):
    """Return a short context snippet from ocr_text matching any keyword in query."""
    ocr = e.get("ocr_text") or ""
    terms = [t for t in re.split(r"\s+", (query or "").strip().lower()) if t]
    if not ocr or not terms:
        return ""
    low = ocr.lower()
    positions = [low.find(t) for t in terms if low.find(t) != -1]
    if not positions:
        return ""
    pos = min(positions)
    start = max(0, pos - width // 3)
    end = min(len(ocr), start + width)
    snippet = re.sub(r"\s+", " ", ocr[start:end]).strip()
    return ("…" if start > 0 else "") + snippet + ("…" if end < len(ocr) else "")


def evidence_filter(items, year="all", tag="all", dtype="all", text=""):
    terms = [t for t in re.split(r"\s+", (text or "").strip().lower()) if t]
    out = []
    for e in items:
        if year != "all" and e.get("year") != year:
            continue
        if tag != "all" and tag not in (e.get("tags") or []):
            continue
        if dtype != "all" and e.get("doc_type") != dtype:
            continue
        if terms:
            file_names = " ".join(f.get("name", "") for f in (e.get("files") or []))
            haystack = f"{e.get('title', '')} {e.get('description', '')} {file_names} {e.get('ocr_text', '')}".lower()
            if not all(t in haystack for t in terms):
                continue
        out.append(e)
    return out


def _zip_safe(text, limit=60):
    return re.sub(r"[^A-Za-z0-9._ -]", "_", str(text or "")).strip(" .")[:limit] or "item"


def build_evidence_zip(store, items):
    """ZIP of the items' files, in folders  year / first tag / ID_title /  plus index.csv. -> (bytes, [names of unreadable files])"""
    buf, skipped = io.BytesIO(), []
    head = ["ID", "Title", "Academic year", "Document type", "Tags", "Date", "Description", "Link", "Files", "Added by", "Added on"]
    rows = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for e in items:
            tags = e.get("tags") or ["General / Other"]
            folder = f"{_zip_safe(e.get('year') or 'no-year')}/{_zip_safe(tags[0])}/{e.get('id', '')}_{_zip_safe(e.get('title'), 40)}"
            names = []
            for i, f in enumerate(e.get("files", []), 1):
                data = store.read_evidence_file(f["path"])
                if data is None:
                    skipped.append(f"{e.get('id')}: {f.get('name')}")
                    continue
                z.writestr(f"{folder}/{i:02d}_{_zip_safe(f.get('name'), 80)}", data)
                names.append(f.get("name", ""))
            rows.append([e.get("id", ""), e.get("title", ""), e.get("year", ""), e.get("doc_type", ""), "; ".join(tags),
                         e.get("activity_date", ""), e.get("description", ""), e.get("link", ""), "; ".join(names),
                         e.get("uploaded_by", ""), e.get("uploaded_at", "")])
        z.writestr("index.csv", pd.DataFrame(rows, columns=head).to_csv(index=False).encode("utf-8-sig"))
    return buf.getvalue(), skipped


def render_locker(store, user):
    banner(tr("🗄️ Evidence Locker"), trf("{0} — keep minutes, circulars, reports, certificates and photos for IQAC, AQAR and the SSR in one tagged place", store.dept))
    if not can_manage(user, store.dept):
        st.info(tr("Only faculty of this department and the administrator can open the Evidence Locker."))
        return
    st.info(tr("File only what you are happy to keep for accreditation. Avoid documents with students' private details unless they are really needed."))
    t_add, t_browse, t_cov, t_exp = st.tabs([tr("📤 Add Evidence"), tr("🗂️ Browse & Manage"), tr("🧭 Coverage"), tr("📦 Export")])
    with t_add:
        _locker_add(store, user)
    with t_browse:
        _locker_browse(store, user)
    with t_cov:
        _locker_coverage(store)
    with t_exp:
        _locker_export(store)
    if is_admin(user):
        with st.expander(tr("⚙️ Edit the tag list (administrator)")):
            st.caption(tr("One tag per line, shared by all departments. The default list follows the draft NAAC attributes; change it when the final manual is published. Existing items keep their tags."))
            txt = st.text_area(tr("Tags"), value="\n".join(evidence_tags(store.b)), height=260, key="evd_tags_txt")
            c1, c2 = st.columns(2)
            if c1.button(tr("💾 Save tags"), key="evd_tags_save", **STRETCH):
                save_evidence_tags(txt.split("\n"), store.b)
                audit("evidence_tags_saved", user["username"], "")
                st.success(tr("Tags saved."))
            if c2.button(tr("↩️ Restore default tags"), key="evd_tags_reset", **STRETCH):
                save_evidence_tags(EVIDENCE_TAGS_DEFAULT, store.b)
                audit("evidence_tags_reset", user["username"], "")
                st.rerun()


def _evd_check_files(files, existing=0):
    """-> list of problem messages for uploaded files."""
    problems = []
    if existing + len(files) > EVIDENCE_MAX_FILES:
        problems.append(trf("At most {0} files per item.", EVIDENCE_MAX_FILES))
    for f in files:
        ext = Path(f.name).suffix.lower().lstrip(".")
        if ext not in EVIDENCE_EXTS:
            problems.append(trf("'{0}': file type not allowed.", f.name))
        elif f.size > EVIDENCE_MAX_MB * 1024 * 1024:
            problems.append(trf("'{0}' is larger than {1} MB and was skipped.", f.name, EVIDENCE_MAX_MB))
    return problems


def _locker_add(store, user):
    ver = ss.setdefault("evd_ver", 0)
    if ss.pop("evd_ok", None):
        st.success(tr("Evidence saved."))
    all_tags = evidence_tags(store.b)
    with st.form(f"evd_form_{store.slug}_{ver}"):
        title = st.text_input(tr("Title"), max_chars=150)
        c1, c2, c3 = st.columns(3)
        year = c1.selectbox(tr("Academic year"), [y for y in _academic_years() if y != "all"])
        dtype = c2.selectbox(tr("Document type"), EVIDENCE_TYPES, format_func=tr)
        adate = c3.date_input(tr("Date of the activity or document (optional)"), value=None)
        tags = st.multiselect(tr("NAAC attribute / criterion tags"), all_tags, format_func=tr,
                              help=tr("Tags help you find the item later and show which NAAC area it supports."))
        desc = st.text_area(tr("Description (optional)"), max_chars=1000)
        files = st.file_uploader(tr("Files"), type=EVIDENCE_EXTS, accept_multiple_files=True)
        run_ocr = st.checkbox(
            tr("Extract searchable text with OCR (recommended for minutes, resolutions, circulars and scanned PDFs/images)"),
            value=True,
        )
        link = st.text_input(tr("Or a shareable link (Google Drive etc.)"), placeholder="https://drive.google.com/...")
        go = st.form_submit_button(tr("⬆️ Save to the locker"), type="primary", **STRETCH)
    st.caption(trf("Allowed: PDF, Word, PowerPoint, Excel, CSV, text, images, ZIP · max {0} MB per file, up to {1} files per item", EVIDENCE_MAX_MB, EVIDENCE_MAX_FILES))
    if go:
        files, link = list(files or []), (link or "").strip()
        problems = []
        if not title.strip():
            problems.append(tr("Please enter a title."))
        if not files and not link:
            problems.append(tr("Add at least one file or a link."))
        if link and not link.lower().startswith(("http://", "https://")):
            problems.append(tr("The link must start with http:// or https://"))
        problems += _evd_check_files(files)
        if problems:
            for p in problems:
                st.error(p)
            return
        file_pairs = [(f.name, f.getvalue()) for f in files]
        ocr_text = ""
        if run_ocr and file_pairs:
            with st.spinner(tr("Running OCR to index document text…")):
                ocr_text = _extract_evidence_ocr(file_pairs)
        try:
            eid = store.add_evidence(
                {
                    "title": _clean_text(title, 150),
                    "year": year,
                    "doc_type": dtype,
                    "tags": tags or ["General / Other"],
                    "activity_date": adate.isoformat() if adate else "",
                    "description": _clean_text(desc, 1000),
                    "link": link,
                    "ocr_text": ocr_text,
                },
                file_pairs,
                user["username"],
            )
        except StorageError as e:
            st.error(str(e))
            return
        audit("evidence_added", user["username"], f"{store.slug}:{eid}")
        ss["evd_ok"] = True
        ss["evd_ver"] = ver + 1
        st.rerun()


def _locker_browse(store, user):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    used_tags = sorted({t for e in items for t in (e.get("tags") or [])})
    c1, c2, c3 = st.columns(3)
    fy = c1.selectbox(tr("Academic year"), ["all"] + years, format_func=lambda y: tr("All years") if y == "all" else y, key="evd_fy")
    ft = c2.selectbox(tr("Tag"), ["all"] + used_tags, format_func=lambda t: tr("All tags") if t == "all" else tr(t), key="evd_ft")
    fd = c3.selectbox(tr("Document type"), ["all"] + EVIDENCE_TYPES, format_func=lambda d: tr("All types") if d == "all" else tr(d), key="evd_fd")
    q = st.text_input(
        tr("Keyword search (title, description & OCR text of resolutions/documents)"),
        placeholder=tr("e.g. BoS resolution, syllabus revision, committee, budget…"),
        key="evd_q",
    )
    shown = evidence_filter(items, fy, ft, fd, q)
    st.caption(trf("{0} of {1} items shown. Newest first.", len(shown), len(items)))
    limit = ss.get("evd_limit", 15)
    all_tags = evidence_tags(store.b)
    for e in shown[:limit]:
        _locker_item(store, user, e, all_tags, query=q)
    if len(shown) > limit and st.button(tr("Show more"), key="evd_more"):
        ss["evd_limit"] = limit + 15
        st.rerun()


def _locker_item(store, user, e, all_tags, query=""):
    eid = e["id"]
    files = e.get("files", [])
    ocr_badge = " · 🔍 OCR" if (e.get("ocr_text") or "").strip() else ""
    head = f"{eid} · {e.get('title', '')} · {e.get('year', '')} · {', '.join(tr(t) for t in (e.get('tags') or []))}{ocr_badge}"
    with st.expander(head, expanded=bool(query and _evidence_match_snippet(e, query))):
        st.markdown(f"**{tr('Type')}:** {tr(e.get('doc_type', ''))} · **{tr('Date')}:** {e.get('activity_date') or '—'} · "
                    f"{tr('Added')}: {str(e.get('uploaded_at', ''))[:10]} ({e.get('uploaded_by', '')})")
        if e.get("description"):
            st.write(e["description"])
        snippet = _evidence_match_snippet(e, query)
        if snippet:
            st.info(f"**{tr('Matched text')}:** {snippet}")
        if e.get("link"):
            st.markdown(f"🔗 [{tr('Open link')}]({e['link']})")

        if (e.get("ocr_text") or "").strip():
            if st.checkbox(tr("📄 View extracted OCR text"), key=f"evd_ocr_view_{eid}"):
                st.text_area(
                    tr("Extracted text"),
                    value=e["ocr_text"],
                    height=220,
                    disabled=True,
                    key=f"evd_ocr_ro_{eid}",
                )
        elif files:
            if st.button(tr("🔍 Extract searchable text (OCR)"), key=f"evd_ocr_run_{eid}"):
                pairs = []
                for f in files:
                    data = store.read_evidence_file(f["path"])
                    if data is not None:
                        pairs.append((f["name"], data))
                with st.spinner(tr("Running OCR on stored files…")):
                    extracted = _extract_evidence_ocr(pairs)
                if not extracted:
                    st.warning(tr("OCR could not extract readable text."))
                else:
                    store.update_evidence(eid, {"ocr_text": extracted})
                    audit("evidence_ocr_indexed", user["username"], f"{store.slug}:{eid}")
                    st.success(tr("Searchable text extracted."))
                    st.rerun()

        if files and st.checkbox(trf("Show {0} file(s)", len(files)), key=f"evd_show_{eid}"):
            for i, f in enumerate(files):
                link = store.evidence_file_link(f["path"])
                if link:
                    st.markdown(f"📎 [{f['name']}]({link}) · {_fmt_size(f.get('size', 0))}")
                else:
                    data = store.read_evidence_file(f["path"])
                    if data is None:
                        st.warning(trf("{0} could not be read.", f["name"]))
                    else:
                        st.download_button(f"⬇️ {f['name']} ({_fmt_size(len(data))})", data, file_name=f["name"], key=f"evd_dl_{eid}_{i}")
        if st.checkbox(tr("✏️ Edit this item"), key=f"evd_edit_{eid}"):
            year_opts = [y for y in _academic_years() if y != "all"]
            if e.get("year") and e["year"] not in year_opts:
                year_opts.append(e["year"])
            tag_opts = all_tags + [t for t in (e.get("tags") or []) if t not in all_tags]
            with st.form(f"evd_editform_{eid}"):
                title = st.text_input(tr("Title"), value=e.get("title", ""), max_chars=150)
                c1, c2 = st.columns(2)
                year = c1.selectbox(tr("Academic year"), year_opts, index=year_opts.index(e["year"]) if e.get("year") in year_opts else 0)
                dtype = c2.selectbox(tr("Document type"), EVIDENCE_TYPES, format_func=tr,
                                     index=EVIDENCE_TYPES.index(e["doc_type"]) if e.get("doc_type") in EVIDENCE_TYPES else len(EVIDENCE_TYPES) - 1)
                tags = st.multiselect(tr("NAAC attribute / criterion tags"), tag_opts, default=e.get("tags") or [], format_func=tr)
                desc = st.text_area(tr("Description (optional)"), value=e.get("description", ""), max_chars=1000)
                ocr_edit = st.text_area(tr("Extracted OCR text (editable for keyword search)"), value=e.get("ocr_text", ""), height=180)
                link = st.text_input(tr("Or a shareable link (Google Drive etc.)"), value=e.get("link", ""))
                remove = st.multiselect(tr("Remove files"), [f["path"] for f in files],
                                        format_func=lambda p: next((f["name"] for f in files if f["path"] == p), p))
                add = st.file_uploader(tr("Add more files"), type=EVIDENCE_EXTS, accept_multiple_files=True, key=f"evd_add_{eid}")
                go = st.form_submit_button(tr("💾 Save changes"), **STRETCH)
            if go:
                add, link = list(add or []), (link or "").strip()
                problems = []
                if not title.strip():
                    problems.append(tr("Please enter a title."))
                if link and not link.lower().startswith(("http://", "https://")):
                    problems.append(tr("The link must start with http:// or https://"))
                problems += _evd_check_files(add, existing=len(files) - len(remove))
                if len(files) - len(remove) + len(add) == 0 and not link:
                    problems.append(tr("Add at least one file or a link."))
                if problems:
                    for p in problems:
                        st.error(p)
                else:
                    add_pairs = [(f.name, f.getvalue()) for f in add]
                    merged_ocr = ocr_edit.strip()
                    if add_pairs:
                        with st.spinner(tr("Running OCR on newly added files…")):
                            extra_ocr = _extract_evidence_ocr(add_pairs)
                        if extra_ocr:
                            merged_ocr = f"{merged_ocr}\n\n{extra_ocr}".strip() if merged_ocr else extra_ocr
                    store.update_evidence(
                        eid,
                        {
                            "title": _clean_text(title, 150),
                            "year": year,
                            "doc_type": dtype,
                            "tags": tags or ["General / Other"],
                            "description": _clean_text(desc, 1000),
                            "ocr_text": merged_ocr[:100000],
                            "link": link,
                        },
                        add_pairs,
                        remove,
                    )
                    audit("evidence_edited", user["username"], f"{store.slug}:{eid}")
                    st.success(tr("Changes saved."))
                    st.rerun()
        if st.checkbox(tr("🗑️ Delete this item"), key=f"evd_del_{eid}"):
            st.warning(tr("This permanently deletes the item and its files."))
            if st.button(tr("Confirm delete"), key=f"evd_delok_{eid}"):
                store.delete_evidence(eid)
                audit("evidence_deleted", user["username"], f"{store.slug}:{eid}")
                st.rerun()


def _locker_coverage(store):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    all_tags = evidence_tags(store.b)
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    st.markdown(tr("**Number of items by tag and academic year**"))
    rows = [[tr(t)] + [sum(1 for e in items if e.get("year") == y and t in (e.get("tags") or [])) for y in years] for t in all_tags]
    show_df(pd.DataFrame(rows, columns=[tr("Tag")] + years))
    sel = st.selectbox(tr("Academic year"), years, key="evd_cov_year")
    missing = [t for t in all_tags if not any(e.get("year") == sel and t in (e.get("tags") or []) for e in items)]
    if missing:
        st.warning(trf("No evidence yet in {0} for: {1}", sel, ", ".join(tr(t) for t in missing)))
    else:
        st.success(trf("Every tag has at least one item in {0}.", sel))
    totals_by_tag = pd.Series({tr(t): sum(1 for e in items if t in (e.get("tags") or [])) for t in all_tags})
    st.bar_chart(totals_by_tag, color="#7b2ff7")


def _locker_export(store):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    c1, c2 = st.columns(2)
    ey = c1.selectbox(tr("Academic year"), ["all"] + years, format_func=lambda y: tr("All years") if y == "all" else y, key="evd_ex_year")
    et = c2.multiselect(tr("Tags (leave empty for all)"), sorted({t for e in items for t in (e.get("tags") or [])}), format_func=tr, key="evd_ex_tags")
    sel = [e for e in evidence_filter(items, ey) if not et or any(t in (e.get("tags") or []) for t in et)]
    nfiles = sum(len(e.get("files", [])) for e in sel)
    total = sum(f.get("size", 0) for e in sel for f in e.get("files", []))
    st.caption(trf("{0} items, {1} files, about {2}.", len(sel), nfiles, _fmt_size(total)))
    key = (ey, tuple(sorted(et)), len(sel), nfiles)
    if total > EVIDENCE_EXPORT_MAX_MB * 1024 * 1024:
        st.warning(trf("The selection is larger than {0} MB. Narrow it by year or tag.", EVIDENCE_EXPORT_MAX_MB))
    elif sel and st.button(tr("📦 Prepare ZIP"), key="evd_zip_btn", **STRETCH):
        with st.spinner(tr("Preparing…")):
            data, skipped = build_evidence_zip(store, sel)
        ss["evd_zip"] = (key, data, skipped)
    zipped = ss.get("evd_zip")
    if zipped and zipped[0] == key:
        if zipped[2]:
            st.warning(trf("{0} file(s) could not be read and were skipped.", len(zipped[2])))
        st.download_button(tr("📥 Download evidence ZIP"), zipped[1], file_name=f"{store.slug}_evidence_{ey}.zip", mime="application/zip", **STRETCH)

# ======================================================================
# VIEWS/MENTORING — Mentor-Mentee Diary (meetings, goals, private concerns).
# ======================================================================
P_MENTOR = "🧭 Mentor-Mentee Diary"
P_GRIEVANCE = "📮 Grievance Box"
GRIEVANCE_CATEGORIES = ["Academics", "Attendance", "Examination", "Fees / scholarship", "Library", "Laboratory / infrastructure", "Harassment / discrimination", "Other"]
GRIEVANCE_STATUS = ["New", "Under review", "Action taken", "Resolved", "Closed"]

P_EPORTFOLIO = "🎓 e-Portfolio"
EPORTFOLIO_PROGRAMMES = ["Undergraduate", "Postgraduate", "Diploma", "Certificate", "Other"]

P_EVENTS = "🎟️ Events & Certificates"
EVENT_TYPES = ["Seminar / workshop", "NSS / NCC", "Sports", "Cultural", "Other"]
CERTIFICATE_TYPES = ["Participation", "Achievement", "Organiser", "Volunteer", "Other"]
MENTOR_MODES = ["In person", "Phone / video", "Group meeting"]
MENTOR_TOPICS = ["Academics", "Attendance", "Career / higher studies", "Personal / wellbeing",
                 "Finance / scholarship", "Other"]
MENTOR_GOAL_STATUS = ["Open", "In progress", "Done"]
MENTOR_CONCERN_STATUS = ["New", "Seen", "Resolved"]


def _mt_key(store, kind):
    return f"departments/{store.slug}/mentoring/{kind}/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"


def _mt_docs(store, kind, rk=None):
    """[(key, doc)] newest first; optionally only one student's (rk = normalised roll)."""
    rows = sorted(store.b.docs(f"departments/{store.slug}/mentoring/{kind}/"), key=lambda kv: kv[0], reverse=True)
    return [(k, d) for k, d in rows if rk is None or d.get("roll_key") == rk]


def _mt_put(store, kind, key, doc):
    if not key.startswith(f"departments/{store.slug}/mentoring/{kind}/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def _mt_assignments(store):
    return store.b.get(f"departments/{store.slug}/mentoring/assignments", {}) or {}


def _mt_save_assignments(store, data):
    with _LOCK:
        store.b.put(f"departments/{store.slug}/mentoring/assignments", data)


def _mt_goals_panel(store, rk, roll, name, by):
    """Add and review goals for one student. by = 'student' or 'mentor'."""
    with st.form(f"mt_goal_form_{by}_{rk}", clear_on_submit=True):
        goal = st.text_input(tr("New goal"), max_chars=200)
        target = st.text_input(tr("Target (e.g. end of semester, Dec 2026)"), max_chars=60)
        add = st.form_submit_button(tr("➕ Add goal"), **STRETCH)
    if add:
        if not goal.strip():
            st.error(tr("Please write the goal first."))
        else:
            _mt_put(store, "goals", _mt_key(store, "goals"), {
                "roll_key": rk, "roll": roll, "name": name, "goal": _clean_text(goal, 200),
                "target": _clean_text(target, 60), "status": "Open", "added_by": by, "created": now_str()})
            st.rerun()
    goals = _mt_docs(store, "goals", rk)
    if not goals:
        st.info(tr("No goals yet."))
    for key, g in goals:
        with st.container(border=True):
            st.markdown(f"**{g.get('goal', '')}**")
            st.caption(f"{tr('Target')}: {g.get('target') or '—'} · {tr('Added')}: {g.get('created', '')[:10]} · "
                       f"{tr('by ' + g.get('added_by', 'student'))}")
            cur = g.get("status", "Open")
            new = st.selectbox(tr("Status"), MENTOR_GOAL_STATUS, index=MENTOR_GOAL_STATUS.index(cur) if cur in MENTOR_GOAL_STATUS else 0,
                               format_func=tr, key=f"mt_gs_{by}_{key}")
            if new != cur:
                g["status"], g["updated"] = new, now_str()
                _mt_put(store, "goals", key, g)
                st.rerun()


def _mt_meetings_list(store, rk, show_private):
    meetings = _mt_docs(store, "meetings", rk)
    if not meetings:
        st.info(tr("No meetings recorded yet."))
    for key, m in meetings:
        with st.container(border=True):
            st.markdown(f"**{m.get('date', '')}** · {tr(m.get('mode', ''))} · {tr(m.get('topic', ''))}")
            st.markdown(m.get("summary") or "—")
            if m.get("next_steps"):
                st.markdown(f"**{tr('Next steps')}:** {m['next_steps']}")
            if show_private and m.get("private_note"):
                st.caption(f"🔒 {tr('Private note (faculty only)')}: {m['private_note']}")
            st.caption(trf("Recorded by {0}", m.get("mentor", "")))


def _mt_student_login(store):
    st.info(tr("Sign in with your roll number and PIN to open your mentoring diary."))
    with st.form("mt_stu_login"):
        roll = st.text_input(tr("Roll number"))
        pin = st.text_input(tr("PIN"), type="password")
        go = st.form_submit_button(tr("🔓 Sign in"), **STRETCH)
    if go:
        ok, msg = student_login(store.dept, roll.strip(), pin.strip())
        if ok:
            st.rerun()
        st.error(tr(msg))


def _mt_student_view(store, stu):
    rk = stu["key"]
    mentor = (_mt_assignments(store).get(rk) or {}).get("mentor")
    if mentor:
        st.markdown(trf("**Your mentor:** {0}", mentor))
    else:
        st.info(tr("No mentor has been assigned to you yet. You can still set goals and raise concerns."))
    t_meet, t_goal, t_concern = st.tabs([tr("📅 Meetings"), tr("🎯 My goals"), tr("💬 Raise a concern")])
    with t_meet:
        _mt_meetings_list(store, rk, show_private=False)
    with t_goal:
        _mt_goals_panel(store, rk, stu["roll"], stu["name"], "student")
    with t_concern:
        st.caption(tr("Only you and the faculty of your department can see what you write here."))
        with st.form(f"mt_concern_form_{rk}", clear_on_submit=True):
            topic = st.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
            msg = st.text_area(tr("Describe the problem"), max_chars=1500)
            send = st.form_submit_button(tr("📨 Send to my mentor"), type="primary", **STRETCH)
        if send:
            if not msg.strip():
                st.error(tr("Please describe the problem first."))
            else:
                _mt_put(store, "concerns", _mt_key(store, "concerns"), {
                    "roll_key": rk, "roll": stu["roll"], "name": stu["name"], "topic": topic,
                    "message": _clean_text(msg, 1500), "status": "New", "reply": "", "created": now_str()})
                st.success(tr("Your concern has been sent."))
                st.rerun()
        for key, c in _mt_docs(store, "concerns", rk):
            with st.container(border=True):
                st.markdown(f"**{tr(c.get('topic', ''))}** · {c.get('created', '')[:16]} · {tr(c.get('status', 'New'))}")
                st.markdown(c.get("message", ""))
                if c.get("reply"):
                    st.markdown(f"**{tr('Mentor reply')}:** {c['reply']}")


def _mt_teacher_view(store, user):
    roster = store.roster()
    if not roster:
        st.warning(tr("Add the class list under **Students** first. The diary works with roster students."))
        return
    assign = _mt_assignments(store)
    me = user["username"]
    t_assign, t_meet, t_goal, t_inbox, t_export = st.tabs([
        tr("👥 Mentees"), tr("📅 Meetings"), tr("🎯 Goals"), tr("💬 Concerns"), tr("📥 Export")])

    def label(rk):
        r = roster[rk]
        return f"{r['roll']} · {r['name']}"

    with t_assign:
        mentor_name = st.text_input(tr("Mentor (username or name)"), value=me, key="mt_mentor_name").strip() or me
        free = [rk for rk in roster if rk not in assign]
        pick = st.multiselect(tr("Assign students to this mentor"), sorted(free, key=lambda k: roster[k]["roll"]),
                              format_func=label, key="mt_assign_pick")
        if pick and st.button(tr("💾 Assign"), key="mt_assign_go"):
            for rk in pick:
                assign[rk] = {"mentor": mentor_name, "since": now_str()}
            _mt_save_assignments(store, assign)
            audit("mentoring_assigned", me, f"{store.slug}:{len(pick)}")
            st.rerun()
        if assign:
            rows = [[roster[rk]["roll"], roster[rk]["name"], a.get("mentor", "")] for rk, a in assign.items() if rk in roster]
            show_df(pd.DataFrame(rows, columns=[tr("Roll"), tr("Name"), tr("Mentor")]))
            rem = st.multiselect(tr("Remove assignment"), [rk for rk in assign if rk in roster], format_func=label, key="mt_assign_rm")
            if rem and st.button(tr("Remove"), key="mt_assign_rm_go"):
                for rk in rem:
                    assign.pop(rk, None)
                _mt_save_assignments(store, assign)
                st.rerun()

    mine = [rk for rk, a in assign.items() if rk in roster and a.get("mentor") == me]
    scope = st.radio(tr("Show"), ["mine", "all"], horizontal=True, key="mt_scope",
                     format_func=lambda s: tr("My mentees") if s == "mine" else tr("All students"))
    pool = sorted(mine if scope == "mine" else list(roster), key=lambda k: roster[k]["roll"])

    def pick_student(slot):
        if not pool:
            st.info(tr("No students to show. Assign mentees in the first tab."))
            return None
        return st.selectbox(tr("Student"), pool, format_func=label, key=f"mt_stu_{slot}")

    with t_meet:
        rk = pick_student("meet")
        if rk:
            with st.form(f"mt_meet_form_{rk}", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                when = c1.date_input(tr("Meeting date"), value=now().date())
                mode = c2.selectbox(tr("Mode"), MENTOR_MODES, format_func=tr)
                topic = c3.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
                summary = st.text_area(tr("What was discussed (the student can see this)"), max_chars=1000)
                steps = st.text_area(tr("Agreed next steps (the student can see this)"), max_chars=600)
                private = st.text_area(tr("Private note (faculty only)"), max_chars=600)
                go = st.form_submit_button(tr("💾 Save meeting record"), type="primary", **STRETCH)
            if go:
                if not summary.strip():
                    st.error(tr("Please write a short summary."))
                else:
                    _mt_put(store, "meetings", _mt_key(store, "meetings"), {
                        "roll_key": rk, "roll": roster[rk]["roll"], "name": roster[rk]["name"], "date": str(when),
                        "mode": mode, "topic": topic, "summary": _clean_text(summary, 1000),
                        "next_steps": _clean_text(steps, 600), "private_note": _clean_text(private, 600),
                        "mentor": me, "created": now_str()})
                    audit("mentoring_meeting", me, f"{store.slug}:{rk}")
                    st.success(tr("Meeting saved."))
                    st.rerun()
            _mt_meetings_list(store, rk, show_private=True)

    with t_goal:
        rk = pick_student("goal")
        if rk:
            _mt_goals_panel(store, rk, roster[rk]["roll"], roster[rk]["name"], "mentor")

    with t_inbox:
        allc = _mt_docs(store, "concerns")
        if not allc:
            st.info(tr("No concerns raised yet."))
        new_n = sum(1 for _, c in allc if c.get("status") == "New")
        if allc:
            st.caption(trf("{0} concern(s), {1} new", len(allc), new_n))
        for key, c in allc:
            with st.expander(f"{'🔴' if c.get('status') == 'New' else '⚪'} {c.get('roll', '')} · {c.get('name', '')} · "
                             f"{tr(c.get('topic', ''))} · {c.get('created', '')[:10]}"):
                st.markdown(c.get("message", ""))
                with st.form(f"mt_reply_{key}"):
                    reply = st.text_area(tr("Reply to the student"), value=c.get("reply", ""), max_chars=1000)
                    cur = c.get("status", "New")
                    status = st.selectbox(tr("Status"), MENTOR_CONCERN_STATUS,
                                          index=MENTOR_CONCERN_STATUS.index(cur) if cur in MENTOR_CONCERN_STATUS else 0, format_func=tr)
                    save = st.form_submit_button(tr("💾 Save"), **STRETCH)
                if save:
                    c["reply"], c["status"], c["replied_by"], c["updated"] = _clean_text(reply, 1000), status, me, now_str()
                    _mt_put(store, "concerns", key, c)
                    audit("mentoring_concern_updated", me, f"{store.slug}:{key.rsplit('/', 1)[-1]}")
                    st.rerun()

    with t_export:
        meetings = _mt_docs(store, "meetings")
        if not meetings:
            st.info(tr("No meetings recorded yet."))
        else:
            df = pd.DataFrame([{"Date": m.get("date"), "Roll": m.get("roll"), "Name": m.get("name"), "Mentor": m.get("mentor"),
                                "Mode": m.get("mode"), "Topic": m.get("topic"), "Summary": m.get("summary"),
                                "Next steps": m.get("next_steps")} for _, m in meetings])
            st.metric(tr("Meetings recorded"), len(df))
            st.download_button(tr("📥 Download meeting records (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"{store.slug}_mentoring_meetings.csv", mime="text/csv")


def _grievance_key(store):
    return f"departments/{store.slug}/grievances/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(3)}"


def _grievance_docs(store, roll_key=None):
    rows = sorted(store.b.docs(f"departments/{store.slug}/grievances/"), key=lambda kv: kv[0], reverse=True)
    if roll_key is None:
        return rows
    return [(k, d) for k, d in rows if d.get("roll_key") == roll_key]


def _grievance_put(store, key, doc):
    if not key.startswith(f"departments/{store.slug}/grievances/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def render_grievance(store, user):
    banner(tr("📮 Grievance Box"),
           trf("{0} — submit, track and resolve departmental grievances", store.dept))
    if can_manage(user, store.dept):
        docs = _grievance_docs(store)
        c1, c2, c3 = st.columns([2, 1.4, 1.4])
        status = c1.selectbox(tr("Filter by status"), ["all"] + GRIEVANCE_STATUS, format_func=lambda x: tr("All statuses") if x == "all" else tr(x), key="grv_status")
        category = c2.selectbox(tr("Filter by category"), ["all"] + GRIEVANCE_CATEGORIES, format_func=lambda x: tr("All categories") if x == "all" else tr(x), key="grv_category")
        query = c3.text_input(tr("Search"), key="grv_search").strip().lower()
        shown = [(k, d) for k, d in docs
                 if (status == "all" or d.get("status") == status)
                 and (category == "all" or d.get("category") == category)
                 and (not query or query in (d.get("message", "") + " " + d.get("name", "") + " " + d.get("roll", "")).lower())]
        st.caption(trf("{0} grievance(s) shown.", len(shown)))
        if not shown:
            st.info(tr("No grievances match this filter."))
        for key, g in shown:
            with st.container(border=True):
                head = f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}"
                if g.get("name") or g.get("roll"):
                    head += f" · {g.get('name') or '—'} ({g.get('roll') or '—'})"
                else:
                    head += f" · {tr('Anonymous')}"
                st.markdown(head)
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
                col1, col2 = st.columns([1.2, 2])
                new_status = col1.selectbox(tr("Update status"), GRIEVANCE_STATUS,
                                            index=GRIEVANCE_STATUS.index(g.get("status", "New")) if g.get("status", "New") in GRIEVANCE_STATUS else 0,
                                            format_func=tr, key=f"grv_st_{key}")
                reply = col2.text_area(tr("Department response"), value=g.get("reply", ""), max_chars=1000, key=f"grv_rp_{key}")
                if st.button(tr("💾 Save response"), key=f"grv_save_{key}", **STRETCH):
                    g["status"] = new_status
                    g["reply"] = _clean_text(reply, 1000)
                    g["updated"] = now_str()
                    g["updated_by"] = user.get("username", "") if user else ""
                    _grievance_put(store, key, g)
                    audit("grievance_updated", user.get("username", "") if user else "", f"{store.slug}/{key}")
                    st.success(tr("Grievance updated."))
                    st.rerun()
        return

    stu = current_student(store.dept)
    ref_key = f"stu_grv_ref_{store.slug}"      # "stu_" keys are cleared on student logout
    with st.form("grievance_form", clear_on_submit=True):
        anonymous = st.checkbox(tr("Submit anonymously"), value=not bool(stu), key="grv_anon")
        name = "" if anonymous or not stu else stu.get("name", "")
        roll = "" if anonymous or not stu else stu.get("roll", "")
        if not anonymous and not stu:
            name = st.text_input(tr("Your name (optional)"), max_chars=80)
            roll = st.text_input(tr("Roll number (optional)"), max_chars=30)
        category = st.selectbox(tr("Grievance category"), GRIEVANCE_CATEGORIES, format_func=tr, key="grv_cat")
        message = st.text_area(tr("Describe your grievance"), max_chars=2000, height=180)
        send = st.form_submit_button(tr("📨 Submit grievance"), type="primary", **STRETCH)
    if send:
        if not message.strip():
            st.error(tr("Please describe your grievance first."))
        else:
            key = _grievance_key(store)
            doc = {"category": category, "message": _clean_text(message, 2000), "status": "New", "reply": "",
                   "name": _clean_text(name, 80), "roll": _clean_text(roll, 30),
                   "roll_key": norm_roll(roll) if roll else "", "created": now_str()}
            _grievance_put(store, key, doc)
            actor = "anonymous" if anonymous else user.get("username", "") if user else (stu.get("roll", "") if stu else "guest")
            audit("grievance_submitted", actor, f"{store.slug}/{key}")
            st.session_state[ref_key] = key.rsplit("/", 1)[-1]
            st.rerun()
    if st.session_state.get(ref_key):
        st.success(tr("Grievance submitted. Copy and keep this reference number:"))
        st.code(st.session_state[ref_key], language=None)
        if st.button(tr("I have saved it"), key="grv_ref_done"):
            del st.session_state[ref_key]
            st.rerun()
    with st.expander(tr("🔎 Track a grievance by reference number")):
        ref = st.text_input(tr("Reference number"), key="grv_lookup").strip().lower()
        if ref:
            found = None
            if re.fullmatch(r"\d{20}-[0-9a-f]{6}", ref):
                found = store.b.get(f"departments/{store.slug}/grievances/{ref}", None)
            if not found:
                st.error(tr("No grievance with this reference number in this department."))
            else:
                st.markdown(f"**{tr(found.get('category', 'Other'))}** · {found.get('created', '')[:10]} · {tr(found.get('status', 'New'))}")
                if found.get("reply"):
                    st.info(trf("**Department response:** {0}", found.get("reply")))
                else:
                    st.caption(tr("No response yet."))
    if stu:
        mine = _grievance_docs(store, norm_roll(stu.get("roll", "")))
        st.markdown(tr("### My grievances"))
        if not mine:
            st.info(tr("You have not submitted any grievance yet."))
        for key, g in mine:
            with st.container(border=True):
                st.markdown(f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}")
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
    else:
        st.caption(tr("Anonymous grievances cannot be linked to your student login. Save the reference number shown after submission."))


def _ep_profile_key(store, rk):
    return f"departments/{store.slug}/eportfolio/profile/{rk}"


def _ep_photo_key(store, rk, ext="png"):
    return f"departments/{store.slug}/eportfolio/files/{rk}_photo.{ext}"


def _ep_get_profile(store, rk):
    return store.b.get(_ep_profile_key(store, rk), None) or {}


def _ep_save_profile(store, rk, profile):
    with _LOCK:
        store.b.put(_ep_profile_key(store, rk), profile)


def _ep_academic_rows(store, rk):
    """Academic record pulled from this department's assessment submissions."""
    rows = []
    for sub in store.submissions():
        if norm_roll(sub.get("roll_no", "")) != rk:
            continue
        finalised = sub.get("status") == "finalized"
        t = totals(sub) if finalised else {"obtained": None, "max": None, "percent": None, "grade": "", "passed": None}
        rows.append({
            "Assessment": sub.get("test_title") or "General assessment",
            "Submitted": (sub.get("timestamp") or "")[:10],
            "Status": "Finalised" if finalised else "Pending",
            "Marks": t.get("obtained"),
            "Max": t.get("max"),
            "Percent": t.get("percent"),
            "Grade": t.get("grade") or "",
            "Result": ("PASS" if t.get("passed") else "FAIL") if finalised else "",
        })
    return rows


def _ep_profile_panel(store, rk, stu, user, can_edit):
    profile = _ep_get_profile(store, rk)
    photo_key = profile.get("photo_key") or ""
    c1, c2 = st.columns([1, 2.2])
    with c1:
        if photo_key:
            try:
                data = store.b.get_file(photo_key)
                if data:
                    st.image(data, use_container_width=True)
            except Exception:
                st.info(tr("Profile photo is not available."))
        else:
            st.info(tr("No profile photo uploaded yet."))
    with c2:
        st.markdown(f"### {profile.get('name') or stu.get('name', '')}")
        st.caption(trf("Roll No. {0} · Department of {1}", stu.get('roll', ''), store.dept))
        info = [
            (tr("Programme"), profile.get("programme") or "—"),
            (tr("Semester"), profile.get("semester") or stu.get("semester") or "—"),
            (tr("Email"), profile.get("email") or "—"),
            (tr("Phone"), profile.get("phone") or "—"),
            (tr("Date of birth"), profile.get("dob") or "—"),
        ]
        for label, value in info:
            st.markdown(trf("**{0}:** {1}", label, value))
        if profile.get("bio"):
            st.markdown(tr("**About me**"))
            st.write(profile.get("bio"))
    if not can_edit:
        return
    st.markdown("---")
    st.markdown(tr("### Edit student profile"))
    with st.form(f"ep_profile_form_{rk}", clear_on_submit=False):
        e1, e2 = st.columns(2)
        name = e1.text_input(tr("Full name"), value=profile.get("name") or stu.get("name", ""), max_chars=100)
        programme = e2.selectbox(tr("Programme"), EPORTFOLIO_PROGRAMMES,
                                 index=EPORTFOLIO_PROGRAMMES.index(profile.get("programme")) if profile.get("programme") in EPORTFOLIO_PROGRAMMES else 0,
                                 format_func=tr)
        e3, e4 = st.columns(2)
        semester = e3.text_input(tr("Semester"), value=profile.get("semester") or stu.get("semester", ""), max_chars=30)
        email = e4.text_input(tr("Email"), value=profile.get("email", ""), max_chars=120)
        e5, e6 = st.columns(2)
        phone = e5.text_input(tr("Phone"), value=profile.get("phone", ""), max_chars=20)
        # without explicit limits Streamlit only offers about 10 years either side of today
        first_dob, today = datetime(1940, 1, 1).date(), now().date()
        saved = parse_dt(f"{profile.get('dob', '')} 00:00")
        saved = saved.date() if saved and first_dob <= saved.date() <= today else None
        dob = e6.date_input(tr("Date of birth"), value=saved, min_value=first_dob, max_value=today)
        bio = st.text_area(tr("About me"), value=profile.get("bio", ""), max_chars=1000, height=140)
        photo = st.file_uploader(tr("Profile photo (PNG or JPG)"), type=["png", "jpg", "jpeg"], key=f"ep_photo_{rk}")
        save = st.form_submit_button(tr("💾 Save profile"), type="primary", **STRETCH)
    if save:
        doc = dict(profile)
        doc.update({
            "roll_key": rk, "roll": stu.get("roll", ""), "name": _clean_text(name, 100),
            "programme": programme, "semester": _clean_text(semester, 30),
            "email": _clean_text(email, 120), "phone": _clean_text(phone, 20),
            "dob": dob.isoformat() if dob else profile.get("dob", ""),
            "bio": _clean_text(bio, 1000), "updated": now_str(),
            "updated_by": user.get("username", "") if user else "student",
        })
        if photo is not None:
            ext = Path(photo.name).suffix.lower().lstrip(".") or "png"
            key = _ep_photo_key(store, rk, ext)
            try:
                store.b.put_file(key, photo.getvalue(), photo.type or "image/png")
                doc["photo_key"] = key
            except Exception as exc:
                st.error(trf("Could not save the photo: {0}", exc))
        _ep_save_profile(store, rk, doc)
        audit("eportfolio_profile_saved", user.get("username", "") if user else stu.get("roll", ""), f"{store.slug}/{rk}")
        st.success(tr("Profile saved."))
        st.rerun()


def _ep_academic_panel(store, rk, stu):
    rows = _ep_academic_rows(store, rk)
    st.markdown(tr("### Academic record"))
    finalised = [r for r in rows if r["Status"] == "Finalised"]
    percents = [float(r["Percent"]) for r in finalised if r["Percent"] is not None]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(tr("Assessments"), len(rows))
    c2.metric(tr("Finalised"), len(finalised))
    c3.metric(tr("Average score"), f"{(sum(percents) / len(percents)):.1f}%" if percents else "—")
    c4.metric(tr("Best score"), f"{max(percents):.1f}%" if percents else "—")
    if not rows:
        st.info(tr("No assessment records are linked to this roll number yet."))
        return
    df = pd.DataFrame(rows)
    show_df(df)
    st.download_button(
        tr("⬇️ Download academic record CSV"), df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"{store.slug}_{rk}_academic_record.csv", mime="text/csv", key=f"ep_csv_{rk}", **STRETCH,
    )
    st.caption(tr("Open My Report Card to download the official report card for any finalised assessment."))


def _ev_event_key(store, event_id):
    return f"departments/{store.slug}/events/{event_id}"


def _ev_registration_key(store, event_id, rk):
    return f"departments/{store.slug}/events/{event_id}/registrations/{rk}"


def _ev_attendance_key(store, event_id, rk):
    return f"departments/{store.slug}/events/{event_id}/attendance/{rk}"


def _ev_events(store):
    rows = [(k, d) for k, d in store.b.docs(f"departments/{store.slug}/events/")]
    return sorted(rows, key=lambda kv: kv[1].get("date") or "", reverse=True)


def _ev_get_event(store, event_id):
    return store.b.get(_ev_event_key(store, event_id), None)


def _ev_save_event(store, event_id, doc):
    with _LOCK:
        store.b.put(_ev_event_key(store, event_id), doc)


def _ev_delete_event(store, event_id):
    with _LOCK:
        store.b.delete(_ev_event_key(store, event_id))
        for k in list(store.b.keys(_ev_registration_key(store, event_id, ""))):
            store.b.delete(k)
        for k in list(store.b.keys(_ev_attendance_key(store, event_id, ""))):
            store.b.delete(k)


def _ev_registrations(store, event_id):
    rows = [(k, d) for k, d in store.b.docs(_ev_registration_key(store, event_id, ""))]
    return sorted(rows, key=lambda kv: kv[1].get("registered_at") or "", reverse=True)


def _ev_attendance(store, event_id):
    return {d.get("roll_key"): d for _, d in store.b.docs(_ev_attendance_key(store, event_id, ""))}


def _ev_certificate_key(cert_id):
    return f"certificates/{cert_id}"


def _ev_get_certificate(cert_id):
    return backend().get(_ev_certificate_key(cert_id), None)


def _ev_save_certificate(cert_id, doc):
    with _LOCK:
        backend().put(_ev_certificate_key(cert_id), doc)


def _ev_qr_png(data):
    """Return a PNG QR code; requires the qrcode package."""
    try:
        import qrcode
    except ImportError as exc:
        raise RuntimeError("QR codes need the 'qrcode' package. Add `qrcode[pil]` to requirements.txt and restart the app.") from exc
    import io
    img = qrcode.make(str(data))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ev_public_url(base_url, params):
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith("http"):
        return ""
    query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items() if v)
    return f"{base}/?{query}"


_BENGALI = re.compile("[\u0980-\u09ff]")


def _ev_bengali_fonts():
    """Register FreeSans (Latin + Bengali) for certificates. Bengali also needs uharfbuzz to join letters correctly."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    folder = "/usr/share/fonts/truetype/freefont/"
    try:
        import uharfbuzz  # noqa: F401
        if "CertBn" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("CertBn", folder + "FreeSans.ttf", shapable=True))
            # FreeSansBold has no Bengali letters, so "bold" also maps to the regular face
            pdfmetrics.registerFontFamily("CertBn", normal="CertBn", bold="CertBn", italic="CertBn", boldItalic="CertBn")
    except Exception as exc:
        raise RuntimeError("Bengali certificates need `uharfbuzz` in requirements.txt and "
                           "`fonts-freefont-ttf` in packages.txt. Add them and reboot the app.") from exc


def _ev_certificate_pdf(cert, event, qr_bytes):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
    cert = dict(cert, issued_by=person_name(cert.get("department"), cert.get("issued_by", ""), cert.get("issued_by_name")))
    # Paragraph() reads its text as markup, so typed values must be escaped
    cert = {k: html_escape(str(v), quote=False) for k, v in cert.items()}
    base_paragraph = Paragraph

    def Paragraph(text, style):          # switch to the Bengali font only where the text needs it
        if _BENGALI.search(text):
            _ev_bengali_fonts()
            style = ParagraphStyle(style.name + "-bn", parent=style, fontName="CertBn", shaping=1)
        return base_paragraph(text, style)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm, title=f"Certificate {cert['cert_id']}")
    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=26, leading=32, textColor=navy, alignment=1)
    sub = ParagraphStyle("s", fontName="Helvetica", fontSize=12, leading=16, textColor=violet, alignment=1)
    body = ParagraphStyle("b", fontName="Helvetica", fontSize=11, leading=15, textColor=colors.black, alignment=1)
    small = ParagraphStyle("sm", fontName="Helvetica", fontSize=8, leading=11, textColor=colors.grey, alignment=1)
    story = [
        Paragraph("CERTIFICATE", title),
        Spacer(1, 4 * mm),
        Paragraph("This is to certify that", sub),
        Spacer(1, 3 * mm),
        Paragraph(f"<b>{cert.get('name', '')}</b>", ParagraphStyle("n", parent=body, fontSize=20, leading=26)),
        Paragraph(f"Roll No. {cert.get('roll', '')}", sub),
        Spacer(1, 4 * mm),
        Paragraph("has successfully participated in", sub),
        Spacer(1, 2 * mm),
        Paragraph(f"<b>{cert.get('event_title', '')}</b>", ParagraphStyle("e", parent=body, fontSize=16, leading=22)),
        Paragraph(f"{cert.get('event_type', '')} · {cert.get('event_date', '')} · {cert.get('venue', '')}", sub),
    ]
    if cert.get("remarks"):
        story += [Spacer(1, 4 * mm), Paragraph(cert.get("remarks"), body)]
    story += [Spacer(1, 8 * mm)]
    info = Table([
        [Paragraph("<b>Certificate ID</b>", body), Paragraph(cert.get("cert_id", ""), body),
         Paragraph("<b>Issued on</b>", body), Paragraph(cert.get("issued_at", "")[:10], body)],
        [Paragraph("<b>Department</b>", body), Paragraph(cert.get("department", ""), body),
         Paragraph("<b>Issued by</b>", body), Paragraph(cert.get("issued_by", ""), body)],
    ], colWidths=[35 * mm, 85 * mm, 30 * mm, 70 * mm])
    info.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b9a8e8")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#efe9ff")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#efe9ff")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(info)
    story += [Spacer(1, 6 * mm)]
    if qr_bytes:
        story.append(Image(io.BytesIO(qr_bytes), width=28 * mm, height=28 * mm))
        story.append(Paragraph("Scan this QR code to verify this certificate.", small))
    story += [Spacer(1, 6 * mm),
              Paragraph("This certificate is computer-generated and can be verified using the QR code or Certificate ID.", small)]
    doc.build(story, onFirstPage=_pdf_logo(28 * mm))
    return buf.getvalue()


def _ev_student_login(store):
    banner(tr("🎟️ Events & Certificates"), trf("Department of {0} — sign in to register and download certificates", store.dept))
    st.info(tr("Sign in with your roll number and PIN to register for events and download certificates."))
    _mt_student_login(store)


def _ev_event_card(store, ev, stu, user):
    eid = ev.get("id")
    with st.container(border=True):
        c1, c2 = st.columns([3, 1.4])
        c1.markdown(f"### {ev.get('title', '')}")
        c1.caption(trf("{0} · {1} · {2}", ev.get('type', ''), ev.get('date', ''), ev.get('venue', '') or '—'))
        if ev.get("description"):
            c1.write(ev.get("description"))
        regs = _ev_registrations(store, eid)
        att = _ev_attendance(store, eid)
        capacity = int(ev.get("capacity") or 0)
        c2.metric(tr("Registered"), len(regs))
        c2.metric(tr("Attended"), len(att))
        if capacity:
            c2.caption(trf("Capacity: {0}", capacity))
        registered = stu and any(d.get("roll_key") == stu.get("key") for _, d in regs)
        attended = stu and stu.get("key") in att
        if attended:
            st.success(tr("✅ Attendance marked."))
        elif registered:
            st.info(tr("You are registered for this event."))
        today = now().date().isoformat()
        opens, closes = ev.get("reg_open") or "", ev.get("reg_close") or ""
        open_now = not (opens and today < opens) and not (closes and today > closes)
        if stu:
            if registered:
                st.button(tr("Registered"), disabled=True, key=f"ev_reg_done_{eid}")
            elif open_now and (not capacity or len(regs) < capacity):
                if st.button(tr("📝 Register"), key=f"ev_reg_{eid}", type="primary", **STRETCH):
                    doc = {"roll_key": stu.get("key"), "roll": stu.get("roll", ""), "name": stu.get("name", ""),
                           "semester": stu.get("semester", ""), "registered_at": now_str()}
                    with _LOCK:
                        store.b.put(_ev_registration_key(store, eid, stu.get("key")), doc)
                    audit("event_registered", stu.get("roll", ""), f"{store.slug}/{eid}")
                    st.success(tr("Registration successful."))
                    st.rerun()
            else:
                st.button(tr("Registration closed"), disabled=True, key=f"ev_closed_{eid}")
        else:
            st.caption(tr("Sign in to register for this event."))


def _ev_student_view(store, user):
    stu = current_student(store.dept)
    if not stu:
        _ev_student_login(store)
        return
    events = _ev_events(store)
    t1, t2, t3 = st.tabs([tr("🎪 Events"), tr("📋 My registrations"), tr("🏅 My certificates")])
    with t1:
        if not events:
            st.info(tr("No events have been published yet."))
        for _, ev in events:
            _ev_event_card(store, ev, stu, user)
    with t2:
        mine = []
        for _, ev in events:
            reg = store.b.get(_ev_registration_key(store, ev.get("id"), stu.get("key")), None)
            if reg:
                att = store.b.get(_ev_attendance_key(store, ev.get("id"), stu.get("key")), None)
                mine.append({"Event": ev.get("title", ""), "Type": ev.get("type", ""), "Date": ev.get("date", ""),
                             "Registered": (reg.get("registered_at") or "")[:10],
                             "Attendance": "Marked" if att else "Pending"})
        if not mine:
            st.info(tr("You have not registered for any event yet."))
        else:
            show_df(pd.DataFrame(mine))
    with t3:
        docs = [(k, d) for k, d in backend().docs("certificates/") if d.get("roll_key") == stu.get("key")]
        docs = sorted(docs, key=lambda kv: kv[1].get("issued_at") or "", reverse=True)
        if not docs:
            st.info(tr("No certificates have been issued to you yet."))
        for key, cert in docs:
            with st.container(border=True):
                st.markdown(f"**{cert.get('event_title', '')}** · {cert.get('certificate_type', '')}")
                st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))
                if st.button(tr("⬇️ Download certificate PDF"), key=f"ev_cert_{key}", **STRETCH):
                    ev = _ev_get_event(store, cert.get("event_id", "")) or {}
                    qr = _ev_qr_png(_ev_public_url(cert.get("base_url", ""), {"goto": "events", "dept": slugify(cert.get("department", "")), "verify": cert.get("cert_id", "")}))
                    try:
                        pdf = _ev_certificate_pdf(cert, ev, qr)
                    except RuntimeError as exc:
                        st.error(str(exc))
                    else:
                        st.download_button(tr("⬇️ Download certificate PDF"), pdf,
                                           file_name=f"{cert.get('cert_id', 'certificate')}.pdf", mime="application/pdf",
                                           key=f"ev_cert_dl_{key}", **STRETCH)


def _ev_faculty_view(store, user):
    t1, t2, t3, t4 = st.tabs([tr("➕ Create event"), tr("🗂️ Manage events"), tr("🏅 Issue certificates"), tr("🔍 Verify certificate")])
    with t1:
        with st.form("ev_create", clear_on_submit=True):
            title = st.text_input(tr("Event title"), max_chars=150)
            etype = st.selectbox(tr("Event type"), EVENT_TYPES, format_func=tr)
            c1, c2 = st.columns(2)
            date = c1.date_input(tr("Event date"), value=now().date())
            venue = c2.text_input(tr("Venue"), max_chars=120)
            description = st.text_area(tr("Description"), max_chars=1000, height=120)
            c3, c4, c5 = st.columns(3)
            reg_open = c3.date_input(tr("Registration opens"), value=now().date())
            reg_close = c4.date_input(tr("Registration closes"), value=now().date() + timedelta(days=7))
            capacity = c5.number_input(tr("Capacity (0 = unlimited)"), min_value=0, step=1, value=0)
            base_url = st.text_input(tr("Public portal URL (for QR codes)"), placeholder="https://your-app.streamlit.app", max_chars=200)
            create = st.form_submit_button(tr("➕ Create event"), type="primary", **STRETCH)
        if create:
            if not title.strip():
                st.error(tr("Please enter the event title."))
            else:
                eid = secrets.token_hex(6)
                doc = {"id": eid, "title": _clean_text(title, 150), "type": etype, "date": date.isoformat(),
                       "venue": _clean_text(venue, 120), "description": _clean_text(description, 1000),
                       "reg_open": reg_open.isoformat(), "reg_close": reg_close.isoformat(),
                       "capacity": int(capacity), "base_url": _clean_text(base_url, 200),
                       "attendance_token": secrets.token_urlsafe(16), "created_by": user.get("username", ""),
                       "created": now_str()}
                _ev_save_event(store, eid, doc)
                audit("event_created", user.get("username", ""), f"{store.slug}/{eid}")
                st.success(trf("Event created. ID: `{0}`", eid))
                st.rerun()
    with t2:
        events = _ev_events(store)
        if not events:
            st.info(tr("No events yet. Create one in the first tab."))
        else:
            pick = st.selectbox(tr("Select event"), [e[0] for e in events],
                                format_func=lambda k: next(f"{d.get('title', '')} ({d.get('date', '')})" for x, d in events if x == k), key="ev_pick")
            ev = dict(events[[x for x, _ in events].index(pick)][1])
            st.markdown(f"### {ev.get('title', '')}")
            st.caption(trf("{0} · {1} · {2}", ev.get('type', ''), ev.get('date', ''), ev.get('venue', '') or '—'))
            if ev.get("description"):
                st.write(ev.get("description"))
            base_url = st.text_input(tr("Public portal URL (for QR codes)"), value=ev.get("base_url", ""), key=f"ev_base_{pick}")
            if st.button(tr("💾 Save portal URL"), key=f"ev_base_save_{pick}", **STRETCH):
                ev["base_url"] = _clean_text(base_url, 200)
                _ev_save_event(store, pick, ev)
                st.success(tr("Portal URL saved."))
                st.rerun()
            url = _ev_public_url(base_url, {"goto": "events", "dept": store.slug, "event": pick, "token": ev.get("attendance_token", "")})
            if url:
                try:
                    qr = _ev_qr_png(url)
                    c1, c2 = st.columns([1, 2])
                    c1.image(qr, caption=tr("Attendance QR code"))
                    c2.write(tr("Students scan this QR code to mark attendance."))
                    c2.code(url, language="text")
                    st.download_button(tr("⬇️ Download QR code"), qr, file_name=f"{pick}_attendance_qr.png",
                                       mime="image/png", key=f"ev_qr_dl_{pick}", **STRETCH)
                except Exception as exc:
                    st.error(str(exc))
            else:
                st.warning(tr("Enter the public portal URL to generate the attendance QR code."))
            st.markdown("---")
            regs = _ev_registrations(store, pick)
            att = _ev_attendance(store, pick)
            st.metric(tr("Registrations"), len(regs))
            st.metric(tr("Attendance marked"), len(att))
            if regs:
                rows = [{"Roll": d.get("roll", ""), "Name": d.get("name", ""), "Semester": d.get("semester", ""),
                         "Registered": (d.get("registered_at") or "")[:10],
                         "Attendance": "Marked" if d.get("roll_key") in att else "Pending"} for _, d in regs]
                show_df(pd.DataFrame(rows))
                st.download_button(tr("⬇️ Download registrations CSV"),
                                   pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig"),
                                   file_name=f"{pick}_registrations.csv", mime="text/csv", key=f"ev_regs_csv_{pick}", **STRETCH)
            else:
                st.info(tr("No registrations yet."))
            st.markdown("---")
            st.markdown(tr("### Mark attendance manually"))
            rk = st.selectbox(tr("Select registered student"), [d.get("roll_key") for _, d in regs if d.get("roll_key") not in att],
                              format_func=lambda k: next(f"{d.get('name', '')} ({d.get('roll', '')})" for _, d in regs if d.get("roll_key") == k),
                              key=f"ev_manual_{pick}") if regs else None
            if rk and st.button(tr("✅ Mark attendance"), key=f"ev_manual_btn_{pick}", **STRETCH):
                reg = dict(store.b.get(_ev_registration_key(store, pick, rk), {}))
                doc = {"roll_key": rk, "roll": reg.get("roll", ""), "name": reg.get("name", ""),
                       "marked_at": now_str(), "method": "Manual"}
                with _LOCK:
                    store.b.put(_ev_attendance_key(store, pick, rk), doc)
                audit("event_attendance_marked", user.get("username", ""), f"{store.slug}/{pick}/{rk}")
                st.success(tr("Attendance marked."))
                st.rerun()
            if st.checkbox(tr("Delete this event"), key=f"ev_del_ok_{pick}"):
                if st.button(tr("🗑️ Delete event"), key=f"ev_del_{pick}", **STRETCH):
                    _ev_delete_event(store, pick)
                    audit("event_deleted", user.get("username", ""), f"{store.slug}/{pick}")
                    st.success(tr("Event deleted."))
                    st.rerun()
    with t3:
        events = _ev_events(store)
        if not events:
            st.info(tr("Create an event first."))
        else:
            pick = st.selectbox(tr("Select event"), [e[0] for e in events],
                                format_func=lambda k: next(f"{d.get('title', '')} ({d.get('date', '')})" for x, d in events if x == k), key="ev_cert_pick")
            ev = dict(events[[x for x, _ in events].index(pick)][1])
            att = _ev_attendance(store, pick)
            if not att:
                st.info(tr("No attendance has been marked for this event yet."))
            else:
                rk = st.selectbox(tr("Select attended student"), sorted(att.keys()),
                                  format_func=lambda k: f"{att[k].get('name', '')} ({att[k].get('roll', '')})", key=f"ev_cert_student_{pick}")
                with st.form(f"ev_cert_form_{pick}_{rk}", clear_on_submit=True):
                    ctype = st.selectbox(tr("Certificate type"), CERTIFICATE_TYPES, format_func=tr)
                    remarks = st.text_area(tr("Remarks (optional)"), max_chars=500)
                    issue = st.form_submit_button(tr("🏅 Issue certificate"), type="primary", **STRETCH)
                if issue:
                    cert_id = f"CERT-{secrets.token_hex(6).upper()}"
                    doc = {"cert_id": cert_id, "event_id": pick, "event_title": ev.get("title", ""),
                           "event_type": ev.get("type", ""), "event_date": ev.get("date", ""), "venue": ev.get("venue", ""),
                           "roll_key": rk, "roll": att[rk].get("roll", ""), "name": att[rk].get("name", ""),
                           "department": store.dept, "certificate_type": ctype, "remarks": _clean_text(remarks, 500),
                           "base_url": ev.get("base_url", ""), "issued_at": now_str(), "issued_by": user.get("username", ""),
                           "issued_by_name": full_name_of(store.dept, user.get("username", "")),
                           "status": "active"}
                    _ev_save_certificate(cert_id, doc)
                    audit("certificate_issued", user.get("username", ""), f"{store.slug}/{pick}/{cert_id}")
                    st.success(trf("Certificate issued. ID: `{0}`", cert_id))
                    st.rerun()
    with t4:
        cert_id = st.text_input(tr("Certificate ID or scanned code"), key="ev_verify_input").strip().upper()
        if cert_id:
            cert = _ev_get_certificate(cert_id)
            if not cert:
                st.error(tr("Certificate not found. Check the ID or scan the QR code again."))
            elif cert.get("status") != "active":
                st.error(tr("This certificate has been revoked."))
            else:
                st.success(tr("✅ Certificate verified."))
                st.markdown(trf("**{0}** ({1}) · Roll No. {2}", cert.get('name', ''), cert.get('department', ''), cert.get('roll', '')))
                st.write(trf("**Event:** {0} · **Type:** {1} · **Date:** {2}", cert.get('event_title', ''), cert.get('event_type', ''), cert.get('event_date', '')))
                st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))


def render_events(store, user):
    banner(tr("🎟️ Events & Certificates"),
           trf("{0} — seminars, NSS/NCC, sports, cultural events and verifiable certificates", store.dept))
    params = st.query_params
    verify_id = (params.get("verify") or "").strip().upper()
    event_id = (params.get("event") or "").strip()
    token = (params.get("token") or "").strip()
    if verify_id:
        st.info(tr("Certificate verification"))
        cert = _ev_get_certificate(verify_id)
        if not cert:
            st.error(tr("Certificate not found. Check the ID or scan the QR code again."))
        elif cert.get("status") != "active":
            st.error(tr("This certificate has been revoked."))
        else:
            st.success(tr("✅ Certificate verified."))
            st.markdown(trf("**{0}** ({1}) · Roll No. {2}", cert.get('name', ''), cert.get('department', ''), cert.get('roll', '')))
            st.write(trf("**Event:** {0} · **Type:** {1} · **Date:** {2}", cert.get('event_title', ''), cert.get('event_type', ''), cert.get('event_date', '')))
            st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))
        return
    if can_manage(user, store.dept):
        _ev_faculty_view(store, user)
        return
    stu = current_student(store.dept)
    if not stu:
        _ev_student_login(store)
        return
    if event_id and token:
        ev = _ev_get_event(store, event_id)
        if not ev or ev.get("attendance_token") != token:
            st.error(tr("This attendance QR code is invalid or has expired."))
        else:
            att = store.b.get(_ev_attendance_key(store, event_id, stu.get("key")), None)
            if att:
                st.success(tr("✅ Attendance already marked for this event."))
            else:
                doc = {"roll_key": stu.get("key"), "roll": stu.get("roll", ""), "name": stu.get("name", ""),
                       "marked_at": now_str(), "method": "QR"}
                with _LOCK:
                    store.b.put(_ev_attendance_key(store, event_id, stu.get("key")), doc)
                audit("event_attendance_marked", stu.get("roll", ""), f"{store.slug}/{event_id}/{stu.get('key')}")
                st.success(trf("✅ Attendance marked for {0}.", ev.get('title', '')))
    _ev_student_view(store, user)


def render_eportfolio(store, user):
    banner(tr("🎓 e-Portfolio"),
           trf("{0} — student profile and academic record", store.dept))
    if can_manage(user, store.dept):
        roster = store.roster()
        if not roster:
            st.info(tr("No student roster yet. Import students under Students to build e-Portfolios."))
            return
        pick = st.selectbox(tr("Select student"), sorted(roster.keys()), format_func=lambda k: f"{roster[k].get('name', '')} ({roster[k].get('roll', '')})", key="ep_pick")
        stu = roster[pick]
        t1, t2 = st.tabs([tr("👤 Student profile"), tr("📚 Academic record")])
        with t1:
            _ep_profile_panel(store, pick, stu, user, can_edit=True)
        with t2:
            _ep_academic_panel(store, pick, stu)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    rk = stu.get("key") or norm_roll(stu.get("roll", ""))
    t1, t2 = st.tabs([tr("👤 My profile"), tr("📚 My academic record")])
    with t1:
        _ep_profile_panel(store, rk, stu, user, can_edit=True)
    with t2:
        _ep_academic_panel(store, rk, stu)


def render_mentoring(store, user):
    banner(tr("🧭 Mentor-Mentee Diary"),
           trf("{0} — meetings, goals and a private place to raise concerns", store.dept))
    if can_manage(user, store.dept):
        _mt_teacher_view(store, user)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    _mt_student_view(store, stu)
# ======================================================================
# APP — Departmental Assessment & Grading Portal - entry point.   Run:  streamlit run question.py
# ======================================================================
def render_lab(user, dept):
    """Attendance page (lab and theory classes). The portal's faculty login is the only login: we hand the signed-in
    teacher/admin and the department's faculty list to lab_attendance.py."""
    banner(tr("📋 Attendance"), tr("Lab and theory class attendance, experiment records and reports"))
    if _lab is None:
        st.error(trf("Attendance is not available: {0}", _lab_import_error))
        st.info(tr("Add lab_attendance.py next to this file and bcrypt, psycopg2-binary and qrcode[pil] to requirements.txt."))
        return
    teachers = _load()["teachers"].get(slugify(dept), {})
    is_adm = user["role"] == "admin"
    _lab.render_embedded({
        "username": user["username"],
        "role": "admin" if is_adm else "teacher",
        "dept": dept,
        "dept_key": slugify(dept),
        "full_name": full_name_of(None if is_adm else dept, user["username"]),
        "roster": [(un, rec.get("full_name", "")) for un, rec in teachers.items()],
    })


def render_faculty_profile(user, dept):
    """Faculty Profile page (publications, seminars, projects, CV). As with Attendance, the portal's login is the
    only login: we hand the signed-in teacher/admin and the department's faculty list to faculty_profile.py."""
    banner(tr("👤 Faculty Profile"), tr("Publications, seminars attended, projects and more"))
    if _fp is None:
        st.error(trf("Faculty Profile is not available: {0}", _fp_import_error))
        st.info(tr("Add faculty_profile.py next to this file and psycopg2-binary, openpyxl and reportlab to requirements.txt."))
        return
    teachers = _load()["teachers"].get(slugify(dept), {})
    is_adm = user["role"] == "admin"
    _fp.render_embedded({
        "username": user["username"],
        "role": "admin" if is_adm else "teacher",
        "dept": dept,
        "dept_key": slugify(dept),
        "full_name": full_name_of(None if is_adm else dept, user["username"]),
        "roster": [(un, rec.get("full_name", "")) for un, rec in teachers.items()],
        "lang": st.session_state.get("lang"),     # the module has its own Bengali labels, so no "tr" is passed
    })


if __name__ == "__main__":
    st.session_state.setdefault("lang", DEFAULT_LANGUAGE)
    apply_theme()
    # Students scanning the attendance QR (?s=<class>&t=<code>) or opening the class-code link (?lc=<department>)
    # land here: show only the student attendance page.
    if ("s" in st.query_params or "lc" in st.query_params) and _lab is not None:
        try:
            _lab.render_student()
        except StorageError as e:
            st.error(trf("💾 Storage problem: {0}", e))
        st.stop()
    apply_admin_reset_secret()
    ensure_admin_bootstrap()
    try:
        maybe_auto_backup()
    except Exception:
        pass            # a failed automatic backup must never stop the portal from opening

    user = current_user()
    dept = st.session_state.get("dept")
    if "flash" in st.session_state:
        st.warning(tr(st.session_state.pop("flash")))

    def allowed_pages():
        pages = [P_HOME, P_FAQ, P_REVIEWS]
        if dept:
            pages += [P_TAKE, P_MATERIALS, P_CARD, P_LIBRARY, P_SURVEY, P_MENTOR, P_GRIEVANCE, P_EPORTFOLIO, P_EVENTS]
        if user is None:
            pages.append(P_LOGIN)
        else:
            if can_manage(user, dept):
                pages += [P_CREATOR, P_TESTS, P_ROSTER, P_UPLOAD, P_EVAL, P_ANALYTICS, P_LOCKER, P_NAAC, P_LAB, P_FACULTY, P_STOCK]
            if is_admin(user):
                pages.append(P_ADMIN)
            pages.append(P_ACCOUNT)
        return pages

    # QR deep links: choose the department BEFORE the page list is built, and apply each link only once
    # (otherwise the visitor could never leave the Events page).
    qp = st.query_params
    link = tuple(qp.get(k, "") for k in ("goto", "dept", "event", "token", "verify"))
    new_link = link[0] == "events" and st.session_state.get("_qr_link") != link
    if new_link:
        wanted = link[1]
        if not wanted and link[4]:      # certificates printed earlier carry no department
            wanted = (_ev_get_certificate(link[4].strip().upper()) or {}).get("department", "")
        match = next((d for d in DEPARTMENTS if wanted in (d, slugify(d))), None)
        if match:
            st.session_state["dept"] = dept = match
    pages = allowed_pages()
    if new_link and P_EVENTS in pages:
        st.session_state["nav"] = P_EVENTS
        st.session_state["_qr_link"] = link
    if user and user.get("must_change"):
        pages = [P_ACCOUNT]

    if "_goto" in st.session_state:
        target = st.session_state.pop("_goto")
        if target in pages:
            st.session_state["nav"] = target
    if st.session_state.get("nav") not in pages:
        st.session_state["nav"] = pages[0]

    with st.sidebar:
        logo = next((p for p in (BASE_DIR / n for n in LOGO_FILES) if p.exists()), None)
        if logo:
            st.image(str(logo), width=110)
        st.radio("🌐 Language / ভাষা", list(LANGS), key="lang", format_func=LANGS.get, horizontal=True)
        st.markdown(tr("## 🎓 Portal"))
        stu = current_student(dept) if dept else None
        if user is not None:
            st.markdown(trf("<span class='role-chip'>{0} · {1}</span>", user['role'].upper(), user['username']), unsafe_allow_html=True)
        elif not stu:
            st.markdown(tr("<span class='role-chip student'>STUDENT / GUEST</span>"), unsafe_allow_html=True)
        st.markdown(trf("**Department:** {0}", dept or tr("— not selected —")))
        if stu:
            st.markdown(trf("<span class='role-chip student'>🎓 {0} · {1}</span>", stu["name"], stu["roll"]), unsafe_allow_html=True)
            if st.button(tr("🚪 Student logout"), key="stu_logout"):
                student_logout()
                for k in [k for k in st.session_state if k.startswith("w_") or k.startswith("stu_")]:
                    del st.session_state[k]
                st.rerun()
        # Compact, role-aware navigation. Page routing and RBAC remain unchanged.
        nav_groups = []
        if user is None:
            nav_groups.append((tr("🎓 Student Zone"), "student", [
                P_TAKE, P_CARD, P_MATERIALS, P_LIBRARY, P_SURVEY,
                P_MENTOR, P_GRIEVANCE, P_EPORTFOLIO, P_EVENTS,
            ]))
        if user is not None and can_manage(user, dept):
            nav_groups.append((tr("👨‍🏫 Faculty Workspace"), "faculty", [
                P_CREATOR, P_TESTS, P_ROSTER, P_UPLOAD, P_EVAL, P_ANALYTICS, P_LAB, P_FACULTY,
            ]))
            nav_groups.append((tr("🏢 Department Management"), "department", [
                P_LIBRARY, P_STOCK, P_MENTOR, P_GRIEVANCE, P_SURVEY, P_EPORTFOLIO, P_EVENTS,
                P_LOCKER, P_NAAC,
            ]))
        if user is not None and is_admin(user):
            nav_groups.append((tr("🛡️ Administration"), "admin", [P_ADMIN]))

        nav_groups.append((tr("ℹ️ Help & Information"), "help", [P_FAQ, P_REVIEWS]))
        access_pages = [P_LOGIN] if user is None else [P_ACCOUNT]
        nav_groups.append((tr("🔐 Account & Access"), "access", access_pages))

        visible_nav_pages = [P_HOME] if P_HOME in pages else []
        for _, _, group_pages in nav_groups:
            visible_nav_pages.extend(p for p in group_pages if p in pages)
        # Keep deep links and the account password-change flow valid.
        if user and user.get("must_change"):
            visible_nav_pages = [P_ACCOUNT] if P_ACCOUNT in pages else []
        if not visible_nav_pages:
            visible_nav_pages = pages[:1]
        if st.session_state.get("nav") not in visible_nav_pages:
            st.session_state["nav"] = visible_nav_pages[0]

        if P_HOME in visible_nav_pages:
            if st.button(
                tr(P_HOME), key="nav_home_button",
                type="primary" if st.session_state.get("nav") == P_HOME else "secondary",
                use_container_width=True,
            ):
                st.session_state["nav"] = P_HOME
                st.rerun()

        for group_label, group_key, group_pages in nav_groups:
            available = [p for p in group_pages if p in visible_nav_pages]
            if not available:
                continue
            active_in_group = st.session_state.get("nav") in available
            with st.expander(group_label, expanded=active_in_group):
                for i, target in enumerate(available):
                    if st.button(
                        tr(target), key=f"nav_{group_key}_{i}",
                        type="primary" if st.session_state.get("nav") == target else "secondary",
                        use_container_width=True,
                    ):
                        st.session_state["nav"] = target
                        st.rerun()

        page = st.session_state.get("nav", visible_nav_pages[0])
        sidebar_guide(user, dept)
        if user:
            st.caption(tr("Session auto-expires after 30 idle minutes."))
        st.caption(trf("© {0} {1}", COPYRIGHT_YEAR, INSTITUTION_NAME))

    if page in TEACHER_PAGES and not can_manage(user, dept):
        audit("access_denied", user["username"] if user else "student", f"{page} / {dept}")
        st.error(tr("⛔ Access denied. This page is restricted to faculty of the selected department."))
        render_footer()
        st.stop()
    if page in ADMIN_PAGES and not is_admin(user):
        audit("access_denied", user["username"] if user else "student", page)
        st.error(tr("⛔ Access denied. Administrators only."))
        render_footer()
        st.stop()

    try:
        if page == P_HOME:
            render_home()
        elif page == P_LOGIN:
            render_login(dept)
        elif page == P_ACCOUNT and user:
            render_account(user)
        elif page == P_ADMIN:
            render_admin(user)
        elif page == P_FAQ:
            render_faq()
        elif page == P_REVIEWS:
            render_reviews(user)
        elif dept is None:
            st.warning(tr("Please select a department on the Home page first."))
        else:
            store = DeptStore(dept)
            if page == P_TAKE:
                render_assessment(store)
            elif page == P_MATERIALS:
                render_study_materials(store)
            elif page == P_UPLOAD:
                render_materials_manager(store, user)
            elif page == P_TESTS:
                render_tests_manager(store, user)
            elif page == P_ROSTER:
                render_roster_manager(store, user)
            elif page == P_CARD:
                render_report_card(store)
            elif page == P_CREATOR:
                render_creator(store)
            elif page == P_EVAL:
                render_evaluation(store, user)
            elif page == P_ANALYTICS:
                render_analytics(store, user)
            elif page == P_LIBRARY:
                render_library(store, user)
            elif page == P_STOCK:
                render_stock(store, user)
            elif page == P_SURVEY:
                render_survey(store, user)
            elif page == P_NAAC:
                render_naac_evidence(store, user)
            elif page == P_LOCKER:
                render_locker(store, user)
            elif page == P_MENTOR:
                render_mentoring(store, user)   
            elif page == P_GRIEVANCE:
                render_grievance(store, user)
            elif page == P_EPORTFOLIO:
                render_eportfolio(store, user)
            elif page == P_EVENTS:
                render_events(store, user)
            elif page == P_LAB:
                render_lab(user, dept)
            elif page == P_FACULTY:
                render_faculty_profile(user, dept)
    except StorageError as e:
        st.error(trf("💾 Storage problem: {0}", e))
        st.info(tr("Check the Supabase keys in Secrets and the setup SQL (Admin Console → Storage & Backup → Test connection)."))

    render_footer()
