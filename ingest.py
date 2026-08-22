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
Late/OT minutes are computed once here so every downstream query is a
cheap read instead of re-deriving attendance logic per request.
"""

import datetime
from openpyxl import load_workbook
from psycopg2.extras import execute_values
from db import get_conn


def _t2min(t):
    if isinstance(t, datetime.time):
        return t.hour * 60 + t.minute + t.second / 60
    return None


def _classify(shift, shift_end, time_out, remarks):
    remarks = (remarks or "").strip()
    ot_min = 0

    if shift == "OFF" or "Rest Day" in remarks:
        return "R", ot_min
    if "Holiday" in remarks and "Missing" not in remarks:
        return "H", ot_min
    if "Leave" in remarks:
        return "V", ot_min
    if "Missing" in remarks:
        return "M", ot_min

    se, to = _t2min(shift_end), _t2min(time_out)
    if se is not None and to is not None and to > 0 and (to - se) > 30:
        ot_min = round(to - se)

    if "Late" in remarks:
        return "L", ot_min
    if "Early Going" in remarks:
        return "E", ot_min
    return "P", ot_min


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

        code, ot_min = _classify(shift, shift_end, time_out, remarks)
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
            "INSERT INTO employees (emp_no, name, dept, grade, status) VALUES (%s,%s,%s,%s,%s) "
            "ON CONFLICT (emp_no) DO UPDATE SET name=EXCLUDED.name, dept=EXCLUDED.dept, "
            "grade=EXCLUDED.grade, status=EXCLUDED.status",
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
