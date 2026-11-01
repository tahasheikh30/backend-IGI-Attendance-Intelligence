"""POST /api/upload, GET /api/uploads and DELETE /api/uploads/{id}."""
import io

import pytest

from tests import fixtures as fx

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def good_rows():
    return [fx.row("1001", "Ali Khan", date="2026-08-20"), fx.row("1001", "Ali Khan", date="2026-08-21", time_in="09:30"),
            fx.row("1002", "Sara Ahmed", date="2026-08-20")]


class TestUpload:
    def test_an_admin_can_upload_an_export(self, client, people):
        r = fx.upload(client, people["admin"]["headers"], good_rows(), "august.xlsx")
        assert r.status_code == 200
        body = r.json()
        assert body["filename"] == "august.xlsx"
        assert body["rows_ingested"] == 3 and body["employees_seen"] == 2
        assert body["period_start"] == "2026-08-20" and body["period_end"] == "2026-08-21"
        assert body["batch_id"] > 0

    def test_the_rows_land_in_the_database(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], good_rows())
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM attendance").fetchone()["n"] == 3
            assert conn.execute("SELECT COUNT(*) AS n FROM employees").fetchone()["n"] == 2

    def test_a_late_arrival_is_classified(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], [fx.row(time_in="09:40", time_out="17:30")])
        with storage.connection() as conn:
            r = conn.execute("SELECT code, late_min FROM attendance").fetchone()
        assert r["code"] == "L" and r["late_min"] == 25

    def test_uploading_the_same_file_twice_does_not_duplicate_rows(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], good_rows())
        fx.upload(client, people["admin"]["headers"], good_rows())
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM attendance").fetchone()["n"] == 3
            assert conn.execute("SELECT COUNT(*) AS n FROM upload_batches").fetchone()["n"] == 2

    def test_a_later_upload_overwrites_the_same_day(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], [fx.row(time_in="09:00")])
        fx.upload(client, people["admin"]["headers"], [fx.row(time_in="10:00")])
        with storage.connection() as conn:
            r = conn.execute("SELECT code, late_min FROM attendance").fetchall()
        assert len(r) == 1 and r[0]["code"] == "L" and r[0]["late_min"] == 45

    def test_the_xlsm_extension_is_accepted(self, client, people):
        assert fx.upload(client, people["admin"]["headers"], good_rows(), "macro.xlsm").status_code == 200

    def test_the_extension_check_ignores_case(self, client, people):
        assert fx.upload(client, people["admin"]["headers"], good_rows(), "EXPORT.XLSX").status_code == 200

    @pytest.mark.parametrize("name", ["export.csv", "export.xls", "export.pdf", "export", "export.xlsx.txt", "xlsx"])
    def test_other_file_types_are_refused(self, client, people, name):
        r = fx.upload(client, people["admin"]["headers"], good_rows(), name)
        assert r.status_code == 400
        assert r.json() == {"detail": "Please upload an .xlsx export from the attendance system"}

    def test_a_missing_file_is_a_422(self, client, people):
        assert client.post("/api/upload", headers=people["admin"]["headers"]).status_code == 422

    def test_a_file_with_the_wrong_columns_says_what_is_missing(self, client, people):
        r = fx.upload(client, people["admin"]["headers"], [{"A": 1}], headers_row=["A", "B"])
        assert r.status_code == 400 and r.json()["detail"]

    def test_a_file_over_25mb_is_refused(self, client, people):
        big = io.BytesIO(b"0" * (25 * 1024 * 1024 + 1))
        r = client.post("/api/upload", headers=people["admin"]["headers"], files={"file": ("big.xlsx", big, XLSX)})
        assert r.status_code == 400 and r.json() == {"detail": "File is too large (max 25MB)."}

    def test_the_temp_file_is_removed_afterwards(self, client, people, monkeypatch):
        import os
        seen = []
        real = os.unlink
        monkeypatch.setattr(os, "unlink", lambda p: (seen.append(p), real(p))[1])
        fx.upload(client, people["admin"]["headers"], good_rows())
        fx.upload(client, people["admin"]["headers"], good_rows(), "bad.csv")
        fx.upload(client, people["admin"]["headers"], [{"A": 1}], headers_row=["A"])
        assert len(seen) == 2 and all(not os.path.exists(p) for p in seen)

    @pytest.mark.parametrize("who,code", [("manager", 403), ("hod", 403)])
    def test_only_admins_may_upload(self, client, people, who, code):
        assert fx.upload(client, people[who]["headers"], good_rows()).status_code == code

    def test_the_refusal_names_the_requirement(self, client, people):
        r = fx.upload(client, people["manager"]["headers"], good_rows())
        assert r.json() == {"detail": "This action requires HR admin access."}

    def test_no_session_is_a_401(self, client):
        assert fx.upload(client, {}, good_rows()).status_code == 401

    def test_nothing_is_stored_when_a_non_admin_tries(self, client, people, storage):
        fx.upload(client, people["manager"]["headers"], good_rows())
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM attendance").fetchone()["n"] == 0


class TestListUploads:
    def test_empty_to_begin_with(self, client, people):
        assert client.get("/api/uploads", headers=people["admin"]["headers"]).json() == []

    def test_newest_first_with_counts_and_period(self, client, people):
        fx.upload(client, people["admin"]["headers"], good_rows(), "first.xlsx")
        fx.upload(client, people["admin"]["headers"], [fx.row("9", "Zed", date="2026-09-01")], "second.xlsx")
        body = client.get("/api/uploads", headers=people["admin"]["headers"]).json()
        assert [b["filename"] for b in body] == ["second.xlsx", "first.xlsx"]
        assert body[1]["row_count"] == 3 and body[1]["employee_count"] == 2
        assert body[1]["period_start"] == "2026-08-20" and body[1]["period_end"] == "2026-08-21"
        assert body[0]["id"] > body[1]["id"] and body[0]["uploaded_at"]

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert client.get("/api/uploads", headers=people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client):
        assert client.get("/api/uploads").status_code == 401


class TestDeleteUpload:
    def test_removes_the_batch_and_the_rows_it_owns(self, client, people, storage):
        bid = client.post  # placeholder to keep names short
        r = fx.upload(client, people["admin"]["headers"], good_rows())
        batch = client.get("/api/uploads", headers=people["admin"]["headers"]).json()[0]["id"]
        d = client.delete(f"/api/uploads/{batch}", headers=people["admin"]["headers"])
        assert d.status_code == 200 and d.json() == {"deleted": batch, "attendance_rows_deleted": 3}
        assert client.get("/api/uploads", headers=people["admin"]["headers"]).json() == []
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM attendance").fetchone()["n"] == 0

    def test_rows_overwritten_by_a_later_upload_are_left_alone(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], good_rows(), "first.xlsx")
        fx.upload(client, people["admin"]["headers"], [fx.row("1001", "Ali Khan", date="2026-08-20")], "second.xlsx")
        first = [b for b in client.get("/api/uploads", headers=people["admin"]["headers"]).json() if b["filename"] == "first.xlsx"][0]["id"]
        d = client.delete(f"/api/uploads/{first}", headers=people["admin"]["headers"])
        assert d.json()["attendance_rows_deleted"] == 2
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM attendance").fetchone()["n"] == 1

    def test_unknown_batch_is_a_404(self, client, people):
        r = client.delete("/api/uploads/9999", headers=people["admin"]["headers"])
        assert r.status_code == 404 and r.json() == {"detail": "Upload record not found"}

    def test_deleting_twice_is_a_404_the_second_time(self, client, people):
        fx.upload(client, people["admin"]["headers"], good_rows())
        batch = client.get("/api/uploads", headers=people["admin"]["headers"]).json()[0]["id"]
        assert client.delete(f"/api/uploads/{batch}", headers=people["admin"]["headers"]).status_code == 200
        assert client.delete(f"/api/uploads/{batch}", headers=people["admin"]["headers"]).status_code == 404

    def test_a_non_numeric_id_is_a_422(self, client, people):
        assert client.delete("/api/uploads/abc", headers=people["admin"]["headers"]).status_code == 422

    def test_employees_are_kept_when_their_upload_is_deleted(self, client, people, storage):
        fx.upload(client, people["admin"]["headers"], good_rows())
        batch = client.get("/api/uploads", headers=people["admin"]["headers"]).json()[0]["id"]
        client.delete(f"/api/uploads/{batch}", headers=people["admin"]["headers"])
        with storage.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM employees").fetchone()["n"] == 2

    @pytest.mark.parametrize("who", ["manager", "hod"])
    def test_admin_only(self, client, people, who):
        assert client.delete("/api/uploads/1", headers=people[who]["headers"]).status_code == 403

    def test_needs_a_session(self, client):
        assert client.delete("/api/uploads/1").status_code == 401
