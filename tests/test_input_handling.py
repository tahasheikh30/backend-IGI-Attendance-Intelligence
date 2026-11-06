"""Regression tests for four findings of the November 2026 security test (ATT-01 to ATT-04): odd input must be
refused with a clean 4xx, never a 500."""
import io
import zipfile
from pathlib import Path

import pytest

from tests.conftest import PASSWORD

ROOT = Path(__file__).resolve().parent.parent
GENERIC_500 = "Something went wrong. Please try again."


class TestNulCharacters:  # ATT-01
    def test_login_username_with_nul_is_refused(self, client, people):
        r = client.post("/api/auth/login", json={"username": "hr-admin\u0000x", "password": PASSWORD})
        assert r.status_code == 422

    def test_login_password_with_nul_is_refused(self, client, people):
        r = client.post("/api/auth/login", json={"username": "hr-admin", "password": "a\u0000b"})
        assert r.status_code == 422

    def test_nul_in_a_nested_list_of_a_body_is_refused(self, client, people):
        body = {"username": "n1", "name": "N", "password": PASSWORD, "role": "hod", "companies": ["IGI\u0000Life"]}
        r = client.post("/api/users", json=body, headers=people["admin"]["headers"])
        assert r.status_code == 422

    @pytest.mark.parametrize("url", [
        "/api/audit?action=a%00b",
        "/api/employees/12%00",
        "/api/overview?company=IGI%00General",
    ])
    def test_nul_in_the_url_is_a_400(self, client, people, url):
        r = client.get(url, headers=people["admin"]["headers"])
        assert r.status_code == 400
        assert r.json() == {"detail": "The request contains an invalid character."}
        assert "x-content-type-options" in r.headers  # the refusal still carries the security headers

    def test_normal_text_still_works(self, client, people):
        assert client.get("/api/audit?action=login", headers=people["admin"]["headers"]).status_code == 200


class TestAuditOffset:  # ATT-02
    def test_a_huge_offset_is_a_422_not_a_500(self, client, people):
        r = client.get("/api/audit?offset=99999999999999999999", headers=people["admin"]["headers"])
        assert r.status_code == 422

    def test_the_largest_allowed_offset_works(self, client, people):
        assert client.get("/api/audit?offset=2147483647", headers=people["admin"]["headers"]).status_code == 200


class TestWorkbookWithEntities:  # ATT-03
    def hostile_xlsx(self) -> bytes:
        from openpyxl import Workbook
        buf = io.BytesIO()
        Workbook().save(buf)
        src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for item in src.namelist():
                data = src.read(item)
                if item == "xl/worksheets/sheet1.xml":
                    data = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "AAAA"><!ENTITY b "&a;&a;&a;&a;">]>'
                            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/>&b;</worksheet>')
                z.writestr(item, data)
        return out.getvalue()

    def test_entity_declarations_give_a_400_not_a_500(self, client, people):
        r = client.post("/api/upload", files={"file": ("x.xlsx", self.hostile_xlsx(), "application/octet-stream")},
                        headers=people["admin"]["headers"])
        assert r.status_code == 400
        assert r.json()["detail"] != GENERIC_500


class TestServerHeaderOff:  # ATT-04
    @pytest.mark.parametrize("name", ["Procfile", "railway.json", "render.yaml", "Dockerfile"])
    def test_every_start_command_hides_the_server_header(self, name):
        assert "--no-server-header" in (ROOT / name).read_text()


class TestUploadFileName:  # ATT-09
    def rows(self):
        from tests.test_api_upload import good_rows
        return good_rows()

    def test_a_nul_in_the_file_name_is_dropped_not_a_500(self, client, people, storage):
        from tests.fixtures import xlsx_bytes
        # built by hand: the test client would percent-encode the NUL, a real client sends the raw byte
        boundary = b"----nulboundary"
        body = (b"--" + boundary + b'\r\nContent-Disposition: form-data; name="file"; filename="a\x00b.xlsx"\r\n'
                b"Content-Type: application/octet-stream\r\n\r\n" + xlsx_bytes(self.rows()) + b"\r\n--" + boundary + b"--\r\n")
        r = client.post("/api/upload", content=body, headers={**people["admin"]["headers"],
                        "content-type": "multipart/form-data; boundary=" + boundary.decode()})
        assert r.status_code == 200
        with storage.connection() as conn:
            assert conn.query_one("SELECT filename FROM upload_batches")["filename"] == "ab.xlsx"

    def test_other_control_characters_and_long_names_are_cleaned(self):
        from app.services.uploads import UploadService
        assert UploadService.clean_filename("x\r\ny\u0007.xlsx") == "xy.xlsx"
        assert len(UploadService.clean_filename("a" * 400 + ".xlsx")) == 255


class TestPythonVersionsAgree:  # ATT-08
    def test_runtime_dockerfile_and_ci_use_the_same_python(self):
        runtime = (ROOT / "runtime.txt").read_text().strip().removeprefix("python-")
        pinned = (ROOT / ".python-version").read_text().strip()
        assert runtime.startswith(pinned + ".")
        assert f"python:{pinned}-slim" in (ROOT / "Dockerfile").read_text()
        assert f'python-version: "{pinned}"' in (ROOT / ".github/workflows/tests.yml").read_text()
