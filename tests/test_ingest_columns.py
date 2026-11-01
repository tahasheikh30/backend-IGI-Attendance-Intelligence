"""
Reading the export's header row. Different exports from the source system arrive with different column sets and
orders, so ingest maps each field by the header's NAME, and says exactly which columns are missing when it can't.
"""
import random

import pytest
from openpyxl import Workbook

from app.services.ingest import COLUMN_ALIASES, REQUIRED_FIELDS, ColumnMap
from tests.fixtures import HEADERS, make_workbook, row

REQUIRED = ["emp_no", "name", "dept", "date", "shift", "shift_start", "shift_end", "time_in", "time_out"]


def _build_column_map(ws):
    """The field -> column mapping for the header row of a worksheet."""
    return ColumnMap.from_header(next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())).positions


def _cell(row, positions, field):
    return ColumnMap(positions).get(row, field)


def sheet(headers):
    wb = Workbook()
    ws = wb.active
    if headers is not None:
        ws.append(headers)
    return ws


class TestMapping:
    def test_the_real_export_layout_maps_every_field_to_its_column(self):
        m = _build_column_map(make_workbook([], HEADERS).active)
        assert m == {
            "emp_no": 0, "name": 1, "status": 2, "company": 3, "dept": 4, "grade": 5, "date": 6, "day": 7,
            "shift": 8, "shift_start": 9, "shift_end": 11, "time_in": 13, "time_out": 16, "remarks": 19,
        }

    def test_columns_are_found_by_name_whatever_their_order(self):
        shuffled = list(HEADERS)
        random.Random(7).shuffle(shuffled)
        m = _build_column_map(sheet(shuffled))
        for field, header in [("emp_no", "Employee No"), ("dept", "Business Unit"), ("time_out", "Time Out"),
                              ("remarks", "Remarks"), ("company", "Company Name")]:
            assert m[field] == shuffled.index(header)

    def test_header_matching_ignores_case_and_surrounding_spaces(self):
        headers = [h.upper() if i % 2 else f"  {h.lower()}  " for i, h in enumerate(HEADERS)]
        m = _build_column_map(sheet(headers))
        assert set(REQUIRED) <= set(m)

    @pytest.mark.parametrize("field, alias", [
        ("emp_no", "Employee Number"), ("emp_no", "Emp No"), ("emp_no", "EmpNo"),
        ("name", "Name"), ("status", "Status"), ("company", "Company"),
        ("dept", "Department"), ("dept", "Dept"), ("dept", "Business Unit"), ("shift", "Shift"),
    ])
    def test_the_accepted_alternative_header_names(self, field, alias):
        original = {"emp_no": "Employee No", "name": "Employee Name", "status": "Employee Status",
                    "company": "Company Name", "dept": "Business Unit", "shift": "Shift(DWS)"}[field]
        headers = [alias if h == original else h for h in HEADERS]
        assert _build_column_map(sheet(headers))[field] == headers.index(alias)

    def test_when_two_aliases_are_present_the_first_listed_one_wins(self):
        headers = HEADERS + ["Department"]
        assert _build_column_map(sheet(headers))["dept"] == HEADERS.index("Business Unit")

    def test_optional_columns_may_be_absent(self):
        headers = [h for h in HEADERS if h not in ("Employee Status", "Company Name", "Grade", "Day", "Remarks")]
        m = _build_column_map(sheet(headers))
        assert set(REQUIRED) <= set(m)
        for optional in ("status", "company", "grade", "day", "remarks"):
            assert optional not in m

    def test_blank_and_numeric_header_cells_are_tolerated(self):
        headers = [None] + HEADERS[:3] + [None, 42] + HEADERS[3:]
        m = _build_column_map(sheet(headers))
        assert m["emp_no"] == 1
        assert set(REQUIRED) <= set(m)

    def test_the_late_and_early_columns_of_the_source_system_are_not_read(self):
        m = _build_column_map(sheet(HEADERS))
        assert "Late Coming" not in m and "Early Going" not in m
        assert not {"late", "early", "late_coming", "early_going", "holiday"} & set(m)


class TestMissingColumns:
    @pytest.mark.parametrize("field, header", [
        ("emp_no", "Employee No"), ("name", "Employee Name"), ("dept", "Business Unit"), ("date", "Date"),
        ("shift", "Shift(DWS)"), ("shift_start", "Shift Start Time"), ("shift_end", "Shift End Time"),
        ("time_in", "Time In"), ("time_out", "Time Out"),
    ])
    def test_each_required_column_is_reported_by_its_field_name(self, field, header):
        headers = [h for h in HEADERS if h != header]
        with pytest.raises(ValueError) as exc:
            _build_column_map(sheet(headers))
        assert "missing expected column(s)" in str(exc.value)
        assert field in str(exc.value).split("Columns found")[0]

    def test_the_message_lists_every_missing_field_and_every_column_that_was_found(self):
        with pytest.raises(ValueError) as exc:
            _build_column_map(sheet(["Employee No", "Employee Name", "Something Else"]))
        msg = str(exc.value)
        for f in ("dept", "date", "shift", "shift_start", "shift_end", "time_in", "time_out"):
            assert f in msg
        assert "Columns found in the file: Employee No, Employee Name, Something Else" in msg
        assert "emp_no" not in msg.split("Columns found")[0]

    def test_an_empty_sheet_reports_everything_as_missing(self):
        with pytest.raises(ValueError) as exc:
            _build_column_map(sheet(None))
        for f in REQUIRED:
            assert f in str(exc.value)

    def test_a_sheet_with_data_but_no_header_row_is_rejected(self):
        ws = sheet(["1001", "Ali Khan", "Finance"])
        with pytest.raises(ValueError):
            _build_column_map(ws)


class TestCell:
    def test_reads_the_mapped_column(self):
        m = {"name": 1}
        assert _cell(("1001", "Ali"), m, "name") == "Ali"

    def test_an_unmapped_field_is_none(self):
        assert _cell(("1001", "Ali"), {"name": 1}, "grade") is None

    def test_a_row_shorter_than_the_header_is_none_not_an_error(self):
        assert _cell(("1001",), {"name": 1}, "name") is None
        assert _cell((), {"name": 0}, "name") is None

    def test_a_blank_cell_is_none(self):
        assert _cell(("1001", None), {"name": 1}, "name") is None

    def test_zero_is_returned_as_zero_not_none(self):
        assert _cell((0,), {"emp_no": 0}, "emp_no") == 0


def test_every_required_field_has_at_least_one_alias():
    for field in REQUIRED_FIELDS:
        assert COLUMN_ALIASES[field]


def test_the_row_builder_produces_every_header(tmp_path):
    r = row()
    assert set(HEADERS) == set(r)
