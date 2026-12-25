"""Departmental portal - mentoring common."""
import re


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


_BENGALI = re.compile("[\u0980-\u09ff]")
