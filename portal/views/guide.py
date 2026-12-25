"""Departmental portal - guide."""
import re
import streamlit as st
import time
from portal.config import DEPARTMENTS
from portal.i18n import dname, lang, tr
from portal.storage_backends import StorageError
from portal.backups_reviews import add_review, delete_review, list_reviews
from portal.auth import is_admin
from portal.ui import STRETCH, banner

ss = st.session_state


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
