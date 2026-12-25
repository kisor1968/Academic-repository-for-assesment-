"""Departmental portal - bengali."""
import re
import requests
import streamlit as st
import threading
from concurrent.futures import ThreadPoolExecutor
from portal.i18n import lang, tr, trf
from portal.ui import STRETCH

ss = st.session_state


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
