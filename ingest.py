"""
Parses a SAPUI5-style attendance export (.xlsx) and loads it into SQLite.

Expected columns (matches the export this system was built against):
Employee No, Employee Name, Employee Status, Company Name, Business Unit,
Grade, Date, Day, Shift(DWS), Shift Start Time, Clock In ID, Shift End Time,
Date In, Time In, Clock Out ID, Date Out, Time Out, Late Coming,
Early Going, Remarks, Holiday

Each row becomes one (emp_no, date) record classified into a single code:
  P  on time            L  late            E  left early
  M  missing punch      V  on leave        R  rest day / off
  H  holiday
Late/OT minutes are computed once here so every downstream query is a
cheap read instead of re-deriving attendance logic per request.
"""

import datetime
from openpyxl import load_workbook
from db import get_conn


def _t2min(t):
    if isinstance(t, datetime.time):
        return t.hour * 60 + t.minute + t.second / 60
    return None


def _classify(shift, shift_end, time_out, remarks):
    remarks = (remarks or "").strip()
    late_min = 0
    ot_min = 0

    if shift == "OFF" or "Rest Day" in remarks:
        return "R", 0, 0
    if "Holiday" in remarks and "Missing" not in remarks:
        return "H", 0, 0
    if "Leave" in remarks:
        return "V", 0, 0
    if "Missing" in remarks:
        return "M", 0, 0

    se, to = _t2min(shift_end), _t2min(time_out)
    if se is not None and to is not None and to > 0 and (to - se) > 30:
        ot_min = round(to - se)

    if "Late" in remarks:
        return "L", 0, ot_min  # late_min filled by caller from the Late Coming column
    if "Early Going" in remarks:
        return "E", 0, ot_min
    return "P", 0, ot_min


def ingest_file(path: str, filename: str) -> dict:
    wb = load_workbook(path, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(min_row=2, values_only=True))

    employees = {}
    records = []
    dates = []

    for r in rows:
        if r[0] is None:
            continue
        (emp_no, name, status, company, dept, grade, date, day, shift,
         shift_start, clockin_id, shift_end, date_in, time_in, clockout_id,
         date_out, time_out, late, early, remarks, holiday) = r[:21]

        emp_no = str(emp_no)
        employees[emp_no] = (emp_no, name, dept or "Unassigned", grade, status)

        d = date.date().isoformat() if isinstance(date, datetime.datetime) else str(date)
        dates.append(d)

        code, _, ot_min = _classify(shift, shift_end, time_out, remarks)
        late_min = round(_t2min(late) or 0) if code == "L" else 0

        records.append((
            emp_no, d, day, shift,
            shift_start.strftime("%H:%M") if isinstance(shift_start, datetime.time) else None,
            shift_end.strftime("%H:%M") if isinstance(shift_end, datetime.time) else None,
            time_in.strftime("%H:%M:%S") if isinstance(time_in, datetime.time) else None,
            time_out.strftime("%H:%M:%S") if isinstance(time_out, datetime.time) else None,
            late_min, 0, ot_min, code, (remarks or "").strip(),
        ))

    with get_conn() as conn:
        cur = conn.execute("INSERT INTO upload_batches (filename, uploaded_at, period_start, period_end, row_count, employee_count) VALUES (?,?,?,?,?,?)",
                            (filename, datetime.datetime.now().isoformat(timespec="seconds"),
                             min(dates) if dates else None, max(dates) if dates else None,
                             len(records), len(employees)))
        batch_id = cur.lastrowid

        conn.executemany(
            "INSERT INTO employees (emp_no, name, dept, grade, status) VALUES (?,?,?,?,?) "
            "ON CONFLICT(emp_no) DO UPDATE SET name=excluded.name, dept=excluded.dept, grade=excluded.grade, status=excluded.status",
            list(employees.values()),
        )

        conn.executemany(
            "INSERT INTO attendance (emp_no, date, day_name, shift, shift_start, shift_end, time_in, time_out, "
            "late_min, early_min, ot_min, code, remarks, upload_batch_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(emp_no, date) DO UPDATE SET "
            "day_name=excluded.day_name, shift=excluded.shift, shift_start=excluded.shift_start, "
            "shift_end=excluded.shift_end, time_in=excluded.time_in, time_out=excluded.time_out, "
            "late_min=excluded.late_min, early_min=excluded.early_min, ot_min=excluded.ot_min, "
            "code=excluded.code, remarks=excluded.remarks, upload_batch_id=excluded.upload_batch_id",
            [(*rec, batch_id) for rec in records],
        )

    return {
        "batch_id": batch_id,
        "filename": filename,
        "rows_ingested": len(records),
        "employees_seen": len(employees),
        "period_start": min(dates) if dates else None,
        "period_end": max(dates) if dates else None,
    }
