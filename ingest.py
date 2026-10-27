"""
Parses a SAPUI5-style attendance export (.xlsx) and loads it into PostgreSQL.

Expected columns (matches the export this system was built against):
Employee No, Employee Name, Employee Status, Company Name, Business Unit,
Grade, Date, Day, Shift(DWS), Shift Start Time, Clock In ID, Shift End Time,
Date In, Time In, Clock Out ID, Date Out, Time Out, Late Coming,
Early Going, Remarks, Holiday

Each row becomes one (emp_no, date) record classified into a single code:
  P  on time            L  late            E  left early
  M  missing punch      V  on leave        R  rest day / off
  H  holiday
Late/early/OT minutes are computed once here so every downstream query is a
cheap read instead of re-deriving attendance logic per request.

--- Company attendance policy (2026) ---
Lateness and early-leave are judged against fixed company standards, not
whatever the source biometric system's own Remarks column says -- that
system flags "Late" the instant someone is one minute past their exact
shift start, with no grace period, which doesn't reflect how the company
actually wants this treated:

  - LATE_GRACE_TIME (09:15): arriving at or before this time is on-time,
    even if the person's own shift technically starts earlier (e.g. 09:00).
    A person is only marked late if they clock in AFTER 09:15.
  - OFFICIAL_END_TIME (17:30): leaving at or after this time is a full day,
    even if the person's own shift technically ends earlier. Leaving
    BEFORE 17:30 counts as an early departure.
  - EARLY_BIRD_TIME (09:10) / EARLY_BIRD_FLEX_LEAVE_TIME (17:15): arriving
    at or before 09:10 earns the flexibility to leave any time from 17:15
    onward without being flagged as an early departure -- they showed up
    early, so leaving 15 minutes ahead of the standard 17:30 isn't treated
    as leaving early. This only loosens the early-leave threshold; it
    never affects whether someone is marked late.

Both LATE_GRACE_TIME and OFFICIAL_END_TIME only override a row's own
shift_start/shift_end when that shift looks like a standard day shift
(see _STANDARD_START_RANGE/_STANDARD_END_RANGE below) -- an employee on a
genuinely different shift (e.g. an evening shift starting at 14:00) is
judged against their own actual shift times instead, since the
09:30/17:30 standard wouldn't make sense for them. The early-bird
flexibility naturally only ever applies to standard-shift employees too,
since anyone on a materially different shift wouldn't be clocking in
anywhere near 09:10 in the first place.

Overtime is a separate concept from "left late" -- it's still measured
against the person's own actual scheduled shift_end, not the 17:30
standard, since OT should reflect genuine extra hours worked relative to
what they were scheduled for.
"""

import datetime
import zipfile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from psycopg2.extras import execute_values
from db import get_conn

LATE_GRACE_TIME = datetime.time(9, 15)
OFFICIAL_END_TIME = datetime.time(17, 30)
EARLY_BIRD_TIME = datetime.time(9, 10)
EARLY_BIRD_FLEX_LEAVE_TIME = datetime.time(17, 15)

# Only apply the flat 09:30 / 17:30 company standard to shifts that already
# look like a normal day shift -- guards against misjudging genuinely
# different shift patterns (night shifts, split shifts, etc).
_STANDARD_START_RANGE = (datetime.time(6, 0), datetime.time(11, 0))
_STANDARD_END_RANGE = (datetime.time(14, 0), datetime.time(21, 0))


def _t2min(t):
    if isinstance(t, datetime.time):
        return t.hour * 60 + t.minute + t.second / 60
    return None


def _late_cutoff(shift_start):
    if shift_start is None:
        return LATE_GRACE_TIME
    if _STANDARD_START_RANGE[0] <= shift_start <= _STANDARD_START_RANGE[1]:
        return max(shift_start, LATE_GRACE_TIME)
    return shift_start


def _early_cutoff(shift_end, arrived_early):
    # An early-bird arrival earns a looser (earlier) leave threshold,
    # taking priority over the normal shift_end-based cutoff.
    if shift_end is None:
        normal = OFFICIAL_END_TIME
    elif _STANDARD_END_RANGE[0] <= shift_end <= _STANDARD_END_RANGE[1]:
        normal = min(shift_end, OFFICIAL_END_TIME)
    else:
        normal = shift_end
    # Never stricter than the normal rule: a shift that already ends before the flex time keeps its own end.
    if arrived_early:
        return min(EARLY_BIRD_FLEX_LEAVE_TIME, normal)
    return normal


def _is_standard_shift(shift_start):
    return shift_start is None or (_STANDARD_START_RANGE[0] <= shift_start <= _STANDARD_START_RANGE[1])


# --- Column mapping -----------------------------------------------------
# Different exports from the source biometric/HR system have shipped with
# slightly different column sets and orderings (e.g. some include an
# "Employee Status" column, some call the department column "Business
# Unit" and others just "Department", and its position relative to
# "Company Name"/"Grade" isn't fixed). Reading by fixed position (the old
# r[:21] unpacking) silently misaligns every field the moment a real-world
# export doesn't match exactly -- so instead we read the header row once
# and map each logical field to whatever column name is actually present.
#
# Each logical field lists its accepted header aliases, checked in order,
# case-insensitively. Fields not in REQUIRED_FIELDS are optional -- if
# absent, that value is just None/unused downstream.
_COLUMN_ALIASES = {
    "emp_no": ["Employee No", "Employee Number", "Emp No", "EmpNo"],
    "name": ["Employee Name", "Name"],
    "status": ["Employee Status", "Status"],
    "company": ["Company Name", "Company"],
    "dept": ["Business Unit", "Department", "Dept"],
    "grade": ["Grade"],
    "date": ["Date"],
    "day": ["Day"],
    "shift": ["Shift(DWS)", "Shift"],
    "shift_start": ["Shift Start Time"],
    "shift_end": ["Shift End Time"],
    "time_in": ["Time In"],
    "time_out": ["Time Out"],
    "remarks": ["Remarks"],
}

# Every field the ingester actually needs to classify attendance. Anything
# not in this set (status, day, grade) is nice-to-have but optional.
_REQUIRED_FIELDS = ["emp_no", "name", "dept", "date", "shift", "shift_start", "shift_end", "time_in", "time_out"]


def _build_column_map(ws):
    """Reads the header row and returns {logical_field: column_index}."""
    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    header_lookup = {str(h).strip().lower(): i for i, h in enumerate(header_row) if h is not None}

    col_map = {}
    for field, aliases in _COLUMN_ALIASES.items():
        for alias in aliases:
            i = header_lookup.get(alias.strip().lower())
            if i is not None:
                col_map[field] = i
                break

    missing = [f for f in _REQUIRED_FIELDS if f not in col_map]
    if missing:
        found_headers = ", ".join(str(h) for h in header_row if h is not None)
        raise ValueError(
            "This spreadsheet is missing expected column(s): "
            f"{', '.join(missing)}. Columns found in the file: {found_headers}"
        )
    return col_map


def _cell(row, col_map, field):
    i = col_map.get(field)
    if i is None or i >= len(row):
        return None
    return row[i]


def _clean_text(v):
    """Collapses incidental whitespace differences between exports (a
    stray trailing space, a doubled internal space, a stray tab) so the
    same department/company/name doesn't silently split into two
    distinct values across uploads. That matters beyond cosmetics --
    manager/HOD access grants (user_department_access/user_company_access)
    are keyed on this exact text, so a re-upload that spells a department
    slightly differently than the string a grant was created against
    would otherwise orphan that grant, matching zero employees. Leaves
    non-string values (e.g. None for a blank cell) untouched, and turns
    a whitespace-only cell into None rather than "".
    """
    if not isinstance(v, str):
        return v
    v = " ".join(v.split())
    return v or None


def _classify(shift, shift_start, shift_end, time_in, time_out, remarks):
    """Returns (code, late_min, early_min, ot_min)."""
    remarks = (remarks or "").strip()

    if shift == "OFF" or "Rest Day" in remarks:
        return "R", 0, 0, 0
    if "Holiday" in remarks and "Missing" not in remarks:
        return "H", 0, 0, 0
    if "Leave" in remarks:
        return "V", 0, 0, 0
    if "Missing" in remarks:
        return "M", 0, 0, 0

    ti = _t2min(time_in)
    to = _t2min(time_out)

    late_min = 0
    if ti is not None:
        late_min = max(0, round(ti - _t2min(_late_cutoff(shift_start))))

    # Guarded the same way as the late/early standard overrides: a
    # midnight-shift employee clocking in at 00:01 is NOT an "early bird"
    # for a 09:00 schedule just because 00:01 is numerically before 09:10 --
    # only a genuine standard-day-shift employee qualifies.
    arrived_early = (
        ti is not None
        and ti <= _t2min(EARLY_BIRD_TIME)
        and _is_standard_shift(shift_start)
    )

    early_min = 0
    if to is not None and to > 0:
        early_min = max(0, round(_t2min(_early_cutoff(shift_end, arrived_early)) - to))

    ot_min = 0
    se = _t2min(shift_end)
    if se is not None and to is not None and to > 0 and (to - se) > 30:
        ot_min = round(to - se)

    # Precedence matches the source system's own convention (a day that's
    # both late and early gets coded "late" as the primary label) -- but
    # early_min is still stored either way, so "came late AND left early"
    # remains queryable downstream as its own distinct pattern.
    if late_min > 0:
        code = "L"
    elif early_min > 0:
        code = "E"
    else:
        code = "P"

    return code, late_min, early_min, ot_min


def ingest_file(path: str, filename: str) -> dict:
    try:
        wb = load_workbook(path, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, OSError, KeyError):
        raise ValueError("That file isn't a valid .xlsx spreadsheet.")
    ws = wb.active

    col_map = _build_column_map(ws)
    rows = list(ws.iter_rows(min_row=2, values_only=True))

    employees = {}
    records = {}          # keyed by (employee, date): a day repeated in one file keeps its LAST row
    dates = []

    for line_no, r in enumerate(rows, start=2):
        emp_no = _cell(r, col_map, "emp_no")
        if emp_no is None:
            continue
        if _cell(r, col_map, "date") is None:
            continue      # no date, nothing to record

        name = _clean_text(_cell(r, col_map, "name"))
        company = _clean_text(_cell(r, col_map, "company"))
        dept = _clean_text(_cell(r, col_map, "dept"))
        grade = _clean_text(_cell(r, col_map, "grade"))
        status = _clean_text(_cell(r, col_map, "status"))  # optional -- None if the export doesn't include it
        date = _cell(r, col_map, "date")
        day = _cell(r, col_map, "day")
        shift = _cell(r, col_map, "shift")
        shift_start = _cell(r, col_map, "shift_start")
        shift_end = _cell(r, col_map, "shift_end")
        time_in = _cell(r, col_map, "time_in")
        time_out = _cell(r, col_map, "time_out")
        remarks = _cell(r, col_map, "remarks")
        # "Late Coming" / "Early Going" (source system's own flags) and
        # "Holiday" are not read here -- they're no longer used, since
        # late_min/early_min are computed independently from the
        # company's own grace-period policy above.

        emp_no = _clean_text(str(emp_no))
        if not name:
            raise ValueError(f"Row {line_no} (employee {emp_no}) has no employee name; nothing was imported.")
        employees[emp_no] = (emp_no, name, dept or "Unassigned", grade, status, company)

        d = date.date().isoformat() if isinstance(date, datetime.datetime) else str(date)

        code, late_min, early_min, ot_min = _classify(shift, shift_start, shift_end, time_in, time_out, remarks)

        records[(emp_no, d)] = (
            emp_no, d, day, shift,
            shift_start.strftime("%H:%M") if isinstance(shift_start, datetime.time) else None,
            shift_end.strftime("%H:%M") if isinstance(shift_end, datetime.time) else None,
            time_in.strftime("%H:%M:%S") if isinstance(time_in, datetime.time) else None,
            time_out.strftime("%H:%M:%S") if isinstance(time_out, datetime.time) else None,
            late_min, early_min, ot_min, code, (remarks or "").strip(),
        )

    records = list(records.values())
    dates = [rec[1] for rec in records]

    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO upload_batches (filename, uploaded_at, period_start, period_end, row_count, employee_count) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
            (filename, datetime.datetime.now().isoformat(timespec="seconds"),
             min(dates) if dates else None, max(dates) if dates else None,
             len(records), len(employees)),
        )
        batch_id = cur.fetchone()["id"]
        cur.close()

        conn.executemany(
            "INSERT INTO employees (emp_no, name, dept, grade, status, company) VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (emp_no) DO UPDATE SET name=EXCLUDED.name, dept=EXCLUDED.dept, "
            "grade=EXCLUDED.grade, status=EXCLUDED.status, company=EXCLUDED.company",
            list(employees.values()),
        )

        # Bulk upsert via execute_values instead of one round-trip per row --
        # matters once this is talking to a real (network-latency) Postgres
        # host instead of a local SQLite file. page_size batches the INSERT
        # into chunks so one upload doesn't build one enormous statement.
        if records:
            attendance_rows = [(*rec, batch_id) for rec in records]
            execute_values(
                conn.raw.cursor(),
                "INSERT INTO attendance (emp_no, date, day_name, shift, shift_start, shift_end, "
                "time_in, time_out, late_min, early_min, ot_min, code, remarks, upload_batch_id) "
                "VALUES %s "
                "ON CONFLICT (emp_no, date) DO UPDATE SET "
                "day_name=EXCLUDED.day_name, shift=EXCLUDED.shift, shift_start=EXCLUDED.shift_start, "
                "shift_end=EXCLUDED.shift_end, time_in=EXCLUDED.time_in, time_out=EXCLUDED.time_out, "
                "late_min=EXCLUDED.late_min, early_min=EXCLUDED.early_min, ot_min=EXCLUDED.ot_min, "
                "code=EXCLUDED.code, remarks=EXCLUDED.remarks, upload_batch_id=EXCLUDED.upload_batch_id",
                attendance_rows,
                page_size=500,
            )

    return {
        "batch_id": batch_id,
        "filename": filename,
        "rows_ingested": len(records),
        "employees_seen": len(employees),
        "period_start": min(dates) if dates else None,
        "period_end": max(dates) if dates else None,
    }
