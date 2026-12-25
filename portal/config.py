"""Departmental portal - config."""
import os
from pathlib import Path


# ======================================================================
# CONFIG — Central settings. Edit DEPARTMENTS / INSTITUTION_NAME / GRADE_SCALE to suit your college.
# ======================================================================
BASE_DIR = Path(__file__).resolve().parent.parent   # folder holding question.py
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
