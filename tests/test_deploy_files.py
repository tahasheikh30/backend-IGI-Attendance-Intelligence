"""The server deployment files must keep the settings that the security tests depend on."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_systemd_unit_listens_locally_without_server_header():
    unit = (ROOT / "deploy" / "attendance-backend.service").read_text()
    line = next(l for l in unit.splitlines() if l.startswith("ExecStart="))
    assert "--host 127.0.0.1" in line
    assert "--no-server-header" in line
    assert "--no-proxy-headers" in line


def test_dockerfile_keeps_server_header_off_and_proxy_headers_to_the_app():
    cmd = (ROOT / "Dockerfile").read_text().rsplit("CMD", 1)[1]
    assert "--no-server-header" in cmd
    assert "--no-proxy-headers" in cmd
