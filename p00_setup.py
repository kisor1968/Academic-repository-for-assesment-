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

try:                                   # College ERP lives in its own file (erp.py)
    import erp as _erp
except Exception as _e:                # missing package/file: only the ERP page is affected
    _erp = None
    _erp_import_error = str(_e)

ss = st.session_state


