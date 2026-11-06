"""
Importing a SAPUI5-style attendance export (.xlsx).

``AttendanceExportParser`` turns a file into plain data (no database, so it is testable on
its own); ``IngestService`` saves that data in one transaction.

Expected columns (matches the export this system was built against): Employee No, Employee
Name, Employee Status, Company Name, Business Unit, Grade, Date, Day, Shift(DWS), Shift Start
Time, Clock In ID, Shift End Time, Date In, Time In, Clock Out ID, Date Out, Time Out, Late
Coming, Early Going, Remarks, Holiday.

Each row becomes one (employee, date) record with a single code (see ``AttendanceCode``);
late/early/overtime minutes are computed once here so every later query is a cheap read.
"""

import datetime
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.core.clock import Clock
from app.domain.attendance import AttendanceClassifier
from app.exceptions import InvalidExportError
from app.repositories.unit_of_work import UnitOfWork, UnitOfWorkFactory

# Different exports of the source system ship slightly different column sets and orders, so
# fields are found by header name (case-insensitive, first matching alias wins), never by position.
COLUMN_ALIASES: dict[str, list[str]] = {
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

# Needed to classify attendance; the rest (status, day, grade, company) are optional.
REQUIRED_FIELDS = ["emp_no", "name", "dept", "date", "shift", "shift_start", "shift_end", "time_in", "time_out"]

# A department-less employee is still imported, under this name.
UNASSIGNED_DEPARTMENT = "Unassigned"


class ColumnMap:
    """Which column holds each logical field, read once from the header row."""

    def __init__(self, positions: dict[str, int]) -> None:
        self._positions = positions

    @classmethod
    def from_header(cls, header_row: Sequence[Any]) -> "ColumnMap":
        lookup = {str(h).strip().lower(): i for i, h in enumerate(header_row) if h is not None}
        positions: dict[str, int] = {}
        for name, aliases in COLUMN_ALIASES.items():
            for alias in aliases:
                index = lookup.get(alias.strip().lower())
                if index is not None:
                    positions[name] = index
                    break

        missing = [name for name in REQUIRED_FIELDS if name not in positions]
        if missing:
            found = ", ".join(str(h) for h in header_row if h is not None)
            raise InvalidExportError(
                f"This spreadsheet is missing expected column(s): {', '.join(missing)}. "
                f"Columns found in the file: {found}"
            )
        return cls(positions)

    @property
    def positions(self) -> dict[str, int]:
        """A copy of the field -> column index mapping."""
        return dict(self._positions)

    def get(self, row: Sequence[Any], name: str) -> Any:
        """The cell for ``name`` in ``row``; None when the column is absent or the row is short."""
        index = self._positions.get(name)
        if index is None or index >= len(row):
            return None
        return row[index]


def clean_text(value: Any) -> Any:
    """
    Collapse incidental whitespace (trailing space, doubled space, tab) so the same department,
    company or name does not split in two across uploads. That matters beyond looks: access
    grants are keyed on this exact text, so a re-upload spelling a department slightly differently
    would orphan a grant and match nobody. Non-strings pass through; a blank string becomes None.
    """
    if not isinstance(value, str):
        return value
    return " ".join(value.split()) or None


def _hhmm(value: Any, fmt: str) -> str | None:
    return value.strftime(fmt) if isinstance(value, datetime.time) else None


@dataclass
class ParsedExport:
    # (emp_no, name, dept, grade, status, company), one per employee seen
    employees: dict[str, tuple] = field(default_factory=dict)
    # (emp_no, date, day, shift, shift_start, shift_end, time_in, time_out,
    #  late_min, early_min, ot_min, code, remarks), one per (employee, date)
    records: dict[tuple[str, str], tuple] = field(default_factory=dict)

    @property
    def period_start(self) -> str | None:
        return min((date for _, date in self.records), default=None)

    @property
    def period_end(self) -> str | None:
        return max((date for _, date in self.records), default=None)


class AttendanceExportParser:
    def __init__(self, classifier: AttendanceClassifier | None = None) -> None:
        self._classifier = classifier or AttendanceClassifier()

    def parse(self, path: str) -> ParsedExport:
        try:
            # Not read_only: that mode trusts the sheet's declared dimensions, and an export with
            # a stale dimension tag would silently lose rows.
            workbook = load_workbook(path, data_only=True)
        except (zipfile.BadZipFile, InvalidFileException, OSError, KeyError, ValueError, SyntaxError):
            # ValueError / SyntaxError: invalid XML inside the file, or XML entity declarations that defusedxml refuses
            raise InvalidExportError("That file isn't a valid .xlsx spreadsheet.") from None

        try:
            rows = workbook.active.iter_rows(values_only=True)
            columns = ColumnMap.from_header(next(rows, ()))
            parsed = ParsedExport()
            for line_no, row in enumerate(rows, start=2):
                self._read_row(parsed, columns, row, line_no)
            return parsed
        finally:
            workbook.close()

    def _read_row(self, parsed: ParsedExport, columns: ColumnMap, row: Sequence[Any], line_no: int) -> None:
        emp_no = columns.get(row, "emp_no")
        date = columns.get(row, "date")
        if emp_no is None or date is None:
            return  # no employee or no date: nothing to record

        emp_no = clean_text(str(emp_no))
        name = clean_text(columns.get(row, "name"))
        if not name:
            raise InvalidExportError(f"Row {line_no} (employee {emp_no}) has no employee name; nothing was imported.")

        parsed.employees[emp_no] = (
            emp_no,
            name,
            clean_text(columns.get(row, "dept")) or UNASSIGNED_DEPARTMENT,
            clean_text(columns.get(row, "grade")),
            clean_text(columns.get(row, "status")),  # optional: None if the export lacks it
            clean_text(columns.get(row, "company")),
        )

        iso_date = date.date().isoformat() if isinstance(date, datetime.datetime) else str(date)
        shift = columns.get(row, "shift")
        shift_start = columns.get(row, "shift_start")
        shift_end = columns.get(row, "shift_end")
        time_in = columns.get(row, "time_in")
        time_out = columns.get(row, "time_out")
        remarks = columns.get(row, "remarks")

        result = self._classifier.classify(shift, shift_start, shift_end, time_in, time_out, remarks)

        # Keyed by (employee, date): a day repeated within one file keeps its LAST row.
        parsed.records[(emp_no, iso_date)] = (
            emp_no,
            iso_date,
            columns.get(row, "day"),
            shift,
            _hhmm(shift_start, "%H:%M"),
            _hhmm(shift_end, "%H:%M"),
            _hhmm(time_in, "%H:%M:%S"),
            _hhmm(time_out, "%H:%M:%S"),
            result.late_min,
            result.early_min,
            result.ot_min,
            result.code.value,
            (remarks or "").strip(),
        )


class IngestService:
    def __init__(self, uow_factory: UnitOfWorkFactory, parser: AttendanceExportParser, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._parser = parser
        self._clock = clock

    def ingest_file(
        self, path: str, filename: str, on_saved: Callable[[UnitOfWork, dict], None] | None = None
    ) -> dict:
        """Parse the spreadsheet at ``path`` and save it. Nothing is written if the file is invalid.

        ``on_saved`` runs inside the same transaction, after the rows are written and before the commit, so
        something recorded there (the audit entry) is saved with the data or not at all."""
        parsed = self._parser.parse(path)
        records = list(parsed.records.values())

        with self._uow_factory() as uow:
            batch_id = uow.uploads.create(
                filename,
                self._clock.now().isoformat(timespec="seconds"),
                parsed.period_start,
                parsed.period_end,
                len(records),
                len(parsed.employees),
            )
            uow.employees.upsert_many(list(parsed.employees.values()))
            uow.attendance.upsert_many(records, batch_id)
            result = {
                "batch_id": batch_id,
                "filename": filename,
                "rows_ingested": len(records),
                "employees_seen": len(parsed.employees),
                "period_start": parsed.period_start,
                "period_end": parsed.period_end,
            }
            if on_saved is not None:
                on_saved(uow, result)

        return result
