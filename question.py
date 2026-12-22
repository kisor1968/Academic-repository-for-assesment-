# Entry point. Run as before:  streamlit run question.py
# The code lives in the portal/ folder. The files run in the order listed below, in one
# shared namespace, so they behave like the original single file. Do not import them.
import sys as _sys
from pathlib import Path as _Path

_PARTS = [
    "p00_setup.py",
    "p01_config.py",
    "p02_translations_bn.py",
    "p03_i18n.py",
    "p04_grading.py",
    "p05_storage.py",
    "p06_auth.py",
    "p07_ui.py",
    "p08_report.py",
    "p09_theme.py",
    "p10_page_home.py",
    "p11_page_login.py",
    "p12_page_account.py",
    "p13_page_admin.py",
    "p14_page_student.py",
    "p15_page_materials.py",
    "p16_page_tests.py",
    "p17_page_roster.py",
    "p18_page_guide.py",
    "p19_page_bengali.py",
    "p20_page_creator.py",
    "p21_page_evaluation.py",
    "p22_page_library.py",
    "p23_page_analytics.py",
    "p24_page_quality.py",
    "p25_page_evidence.py",
    "p26_page_mentoring.py",
    "p27_app.py",
]

_cache = _sys.__dict__.setdefault("_portal_code_cache", {})   # avoids recompiling on every click

for _name in _PARTS:
    _path = _Path(__file__).resolve().parent / "portal" / _name
    _stamp = _path.stat().st_mtime_ns
    if _cache.get(_path, (None, None))[0] != _stamp:
        _cache[_path] = (_stamp, compile(_path.read_bytes(), str(_path), "exec", dont_inherit=True))
    exec(_cache[_path][1], globals())
