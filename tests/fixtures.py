"""Builders for the test data: spreadsheets in the real export layout, accounts, and a small seeded company."""
import datetime
import io

from openpyxl import Workbook

# The columns of the real SAPUI5 attendance export, in the order the source system writes them.
HEADERS = [
    "Employee No", "Employee Name", "Employee Status", "Company Name", "Business Unit", "Grade", "Date", "Day",
    "Shift(DWS)", "Shift Start Time", "Clock In ID", "Shift End Time", "Date In", "Time In", "Clock Out ID",
    "Date Out", "Time Out", "Late Coming", "Early Going", "Remarks", "Holiday",
]

_UNSET = object()


def _t(value):
    """'09:15' or '09:15:30' -> datetime.time; anything else is passed through (None, text, a time)."""
    if isinstance(value, str) and value.count(":") in (1, 2) and value.replace(":", "").isdigit():
        parts = [int(p) for p in value.split(":")]
        return datetime.time(*parts)
    return value


def _d(value):
    """'2026-08-20' -> datetime.datetime at midnight (what openpyxl gives for a date cell)."""
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def row(emp_no="1001", name="Ali Khan", dept="Finance", company="IGI General", date="2026-08-20",
        time_in="09:00", time_out="17:30", shift="DAY", start="09:00", end="17:30", remarks=None,
        grade="G1", status="Active", day=_UNSET) -> dict:
    """One line of an export. Times are 'HH:MM' strings (or None for no punch); date is 'YYYY-MM-DD'."""
    if day is _UNSET:
        try:
            day = datetime.date.fromisoformat(date).strftime("%A")
        except (ValueError, TypeError):
            day = None
    return {
        "Employee No": emp_no, "Employee Name": name, "Employee Status": status, "Company Name": company,
        "Business Unit": dept, "Grade": grade, "Date": _d(date), "Day": day, "Shift(DWS)": shift,
        "Shift Start Time": _t(start), "Clock In ID": "IN-1", "Shift End Time": _t(end),
        "Date In": _d(date), "Time In": _t(time_in), "Clock Out ID": "OUT-1", "Date Out": _d(date),
        "Time Out": _t(time_out), "Late Coming": None, "Early Going": None, "Remarks": remarks, "Holiday": None,
    }


def make_workbook(rows, headers=None) -> Workbook:
    headers = HEADERS if headers is None else headers
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append([r.get(h) for h in headers])
    return wb


def save_export(tmp_path, rows, name="export.xlsx", headers=None) -> str:
    path = tmp_path / name
    make_workbook(rows, headers).save(path)
    return str(path)


def xlsx_bytes(rows, headers=None) -> bytes:
    buf = io.BytesIO()
    make_workbook(rows, headers).save(buf)
    return buf.getvalue()


def upload(client, headers, rows, filename="export.xlsx", headers_row=None):
    """POST a generated export to /api/upload."""
    return client.post("/api/upload", headers=headers,
                       files={"file": (filename, xlsx_bytes(rows, headers_row),
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})


# ---------------------------------------------------------------------------------------------------------------
# Direct database seeding (used by every test that is not about the spreadsheet itself)
# ---------------------------------------------------------------------------------------------------------------
def add_employee(db, emp_no, name, dept, company="IGI General", grade="G1", status="Active"):
    with db.connection() as conn:
        conn.execute("INSERT INTO employees (emp_no, name, dept, grade, status, company) VALUES (%s,%s,%s,%s,%s,%s)",
                     (emp_no, name, dept, grade, status, company))


def add_day(db, emp_no, date, code="P", late=0, early=0, ot=0, time_in=_UNSET, time_out=_UNSET,
            shift="DAY", remarks="", batch=None, day_name=_UNSET):
    """One attendance row. Punch times default to a plausible pair for the code (none for M, R, H and V)."""
    if time_in is _UNSET:
        time_in = None if code in ("M", "R", "H", "V") else _clock(540 + late)
    if time_out is _UNSET:
        time_out = None if code in ("M", "R", "H", "V") else _clock(1050 - early + ot)
    if day_name is _UNSET:
        day_name = datetime.date.fromisoformat(date).strftime("%A")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO attendance (emp_no, date, day_name, shift, shift_start, shift_end, time_in, time_out, "
            "late_min, early_min, ot_min, code, remarks, upload_batch_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (emp_no, date, day_name, shift, "09:00", "17:30", time_in, time_out, late, early, ot, code, remarks, batch))


def _clock(minutes):
    minutes = int(minutes)
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}:00"


def add_batch(db, filename="seed.xlsx", rows=0, employees=0, start=None, end=None):
    with db.connection() as conn:
        cur = conn.execute(
            "INSERT INTO upload_batches (filename, uploaded_at, period_start, period_end, row_count, employee_count) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
            (filename, "2026-10-01T09:00:00", start, end, rows, employees))
        bid = cur.fetchone()["id"]
        cur.close()
    return bid


def add_user(db, username, role="manager", name=None, active=True, companies=(), departments=()):
    """Insert an account whose password is conftest.PASSWORD. Returns its details."""
    from tests.conftest import PASSWORD, _FAST_HASH
    with db.connection() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, name, password_hash, role, active, created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
            (username, name or username.title(), _FAST_HASH, role, active, "2026-09-01T08:00:00"))
        uid = cur.fetchone()["id"]
        cur.close()
        for c in companies:
            conn.execute("INSERT INTO user_company_access (user_id, company) VALUES (%s,%s)", (uid, c))
        for c, d in departments:
            conn.execute("INSERT INTO user_department_access (user_id, company, dept) VALUES (%s,%s,%s)", (uid, c, d))
    return {"id": uid, "username": username, "name": name or username.title(), "role": role, "password": PASSWORD}


# ---------------------------------------------------------------------------------------------------------------
# The seeded company
# ---------------------------------------------------------------------------------------------------------------
# (emp_no, name, dept, company). Finance exists in BOTH companies on purpose: department names are not unique
# across companies, which most of the access rules are written around. N1 has no company at all.
EMPLOYEES = [
    ("G1", "Ali Khan", "Finance", "IGI General"),
    ("G2", "Sara Ahmed", "Finance", "IGI General"),
    ("G3", "Bilal Raza", "IT", "IGI General"),
    ("L1", "Hina Malik", "Finance", "IGI Life"),
    ("L2", "Omar Farooq", "HR", "IGI Life"),
    ("N1", "Zed Nocompany", "Ops", None),
]

P = "P"
# Per employee: (days before today, code, late_min, early_min, ot_min). Ten days each, 1 = yesterday.
DAYS = {
    # 5 late days (two of them also left early = short shift, one stayed 60 min late = late with OT),
    # 1 missing punch, one more OT day. Late 50%, early 20%, 2.0h OT on 2 days, flagged.
    "G1": [(1, "L", 20, 0, 60), (2, "L", 20, 30, 0), (3, "L", 20, 30, 0), (4, "L", 20, 0, 0), (5, "L", 20, 0, 0),
           (6, "M", 0, 0, 0), (7, "P", 0, 0, 60), (8, "P", 0, 0, 0), (9, "P", 0, 0, 0), (10, "P", 0, 0, 0)],
    # never late, never missing: punctual
    "G2": [(n, P, 0, 0, 0) for n in range(1, 11)],
    # two late days of 10 minutes: 20%
    "G3": [(1, P, 0, 0, 0), (2, "L", 10, 0, 0), (3, P, 0, 0, 0), (4, P, 0, 0, 0), (5, P, 0, 0, 0),
           (6, "L", 10, 0, 0), (7, P, 0, 0, 0), (8, P, 0, 0, 0), (9, P, 0, 0, 0), (10, P, 0, 0, 0)],
    # six late days of 30 minutes: 60%, a chronic latecomer
    "L1": [(n, "L", 30, 0, 0) for n in range(1, 7)] + [(n, P, 0, 0, 0) for n in range(7, 11)],
    # five days at work, three rest days (not scheduled)
    "L2": [(n, P, 0, 0, 0) for n in range(1, 6)] + [(n, "R", 0, 0, 0) for n in range(6, 9)],
    "N1": [(n, P, 0, 0, 0) for n in range(1, 6)],
}


class _Dataset:
    employees = EMPLOYEES
    days = DAYS


DATASET = _Dataset()


def day_iso(today, offset) -> str:
    return (today - datetime.timedelta(days=offset)).isoformat()


def seed_dataset(db, today):
    """Insert EMPLOYEES and DAYS relative to `today`. Everything lands inside the last 30 days."""
    with db.connection() as conn:
        conn.executemany("INSERT INTO employees (emp_no, name, dept, grade, status, company) VALUES (%s,%s,%s,'G1','Active',%s)",
                         [(e, n, d, c) for e, n, d, c in EMPLOYEES])
        recs = []
        for emp, days in DAYS.items():
            for offset, code, late, early, ot in days:
                date = day_iso(today, offset)
                none = code in ("M", "R", "H", "V")
                recs.append((emp, date, datetime.date.fromisoformat(date).strftime("%A"), "DAY", "09:00", "17:30",
                             None if none else _clock(540 + late), None if none else _clock(1050 - early + ot),
                             late, early, ot, code, ""))
        conn.executemany(
            "INSERT INTO attendance (emp_no, date, day_name, shift, shift_start, shift_end, time_in, time_out, "
            "late_min, early_min, ot_min, code, remarks) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", recs)
