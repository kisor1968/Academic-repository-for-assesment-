"""Departmental portal - academic years."""
from portal.storage_backends import now


# ---------------------------------------------------------------- NAAC evidence
def _academic_years(n=6):
    d = now()
    start = d.year if d.month >= 7 else d.year - 1
    return [f"{y}-{str(y + 1)[-2:]}" for y in range(start, start - n, -1)] + ["all"]
