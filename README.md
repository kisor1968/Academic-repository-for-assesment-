# Departmental Assessment & Grading Portal — how to run it

Files to put in the ROOT of your GitHub repository (Streamlit Cloud app: Main file path = question.py)
- question.py        the whole app (single file)
- requirements.txt   Python packages
- packages.txt       system packages (OCR + Bengali PDF font)
- .gitignore         keeps the data/ folder out of GitHub  (data/  __pycache__/  *.pyc)

Secrets (Streamlit Cloud -> app menu -> Settings -> Secrets):
    SUPABASE_URL = "https://xxxx.supabase.co"
    SUPABASE_SERVICE_KEY = "your secret service_role key"
    ADMIN_RESET_PASSWORD = "a temporary admin password (10+ chars, letters+digits)"

One-time Supabase SQL (SQL Editor -> New query -> Run):
    create table if not exists public.documents (
      path text primary key,
      data jsonb not null,
      updated_at timestamptz not null default now()
    );
    create index if not exists documents_path_prefix on public.documents (path text_pattern_ops);
    alter table public.documents enable row level security;

Run locally instead:   pip install -r requirements.txt   then   streamlit run question.py

Python packages (requirements.txt) now include pypdfium2 (draws PDF pages for the preview, the page screenshots and the
"import questions as pictures" feature - free, no system packages needed). packages.txt still lists tesseract-ocr and
poppler-utils (used only for scanned papers) and a Bengali-capable font.

Moving old Google Drive files:  py import_materials.py drive_export --dry-run   then   py import_materials.py drive_export
