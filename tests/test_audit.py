"""The tamper evident audit log: the hash chain, the database's refusal to edit it, and what gets recorded."""
import json

import psycopg2
import pytest

from app.domain.audit import GENESIS, canonical_detail, entry_hash, verify
from tests import fixtures as fx
from tests.conftest import PASSWORD


def build_chain(count=3):
    rows, previous = [], GENESIS
    for i in range(1, count + 1):
        row = {"id": i, "at": f"2026-08-0{i}T10:00:00", "actor_id": 1, "actor_name": "a", "action": "x", "target_type": None,
               "target_id": None, "detail": canonical_detail({"n": i}), "request_id": "r", "ip": "1.1.1.1", "prev_hash": previous}
        row["row_hash"] = entry_hash(previous, row)
        rows.append(row)
        previous = row["row_hash"]
    return rows


class TestHashChain:
    def test_an_empty_log_is_intact(self):
        result = verify([])
        assert result.ok and result.checked == 0 and result.head is None

    def test_an_untouched_chain_verifies_and_reports_its_head(self):
        rows = build_chain()
        result = verify(rows)
        assert result.ok and result.checked == 3 and result.head == rows[-1]["row_hash"]

    def test_the_same_facts_always_hash_the_same(self):
        assert canonical_detail({"b": 1, "a": 2}) == canonical_detail({"a": 2, "b": 1})

    @pytest.mark.parametrize("field,value", [("actor_name", "mallory"), ("action", "other"), ("ip", "9.9.9.9"), ("detail", "{}")])
    def test_changing_any_field_is_detected_at_that_entry(self, field, value):
        rows = build_chain()
        rows[1][field] = value
        result = verify(rows)
        assert not result.ok and result.first_bad_id == 2 and result.checked == 1 and result.head is None

    def test_removing_an_entry_is_detected(self):
        rows = build_chain()
        del rows[1]
        assert verify(rows).first_bad_id == 3

    def test_inserting_a_forged_entry_is_detected(self):
        rows = build_chain()
        forged = dict(rows[0], id=99, action="forged")
        rows.insert(1, forged)
        assert not verify(rows).ok

    def test_swapping_two_entries_is_detected(self):
        rows = build_chain()
        rows[0], rows[1] = rows[1], rows[0]
        assert not verify(rows).ok


def entries(client, headers, **params):
    r = client.get("/api/audit", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def actions(client, headers, **params):
    return [e["action"] for e in reversed(entries(client, headers, **params)["entries"])]


class TestDatabaseRefusesEdits:
    def test_an_entry_cannot_be_changed_or_deleted(self, client, people, storage):
        client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": "newbie", "name": "New Bie", "password": "longenough1", "role": "manager"})
        with storage.connection() as conn:
            with pytest.raises(psycopg2.Error, match="append only"):
                conn.run("UPDATE audit_log SET actor_name = 'someone else'")
        with storage.connection() as conn:
            with pytest.raises(psycopg2.Error, match="append only"):
                conn.run("DELETE FROM audit_log")

    def test_the_log_cannot_be_emptied_with_truncate_either(self, client, people, storage):
        client.post("/api/users", headers=people["admin"]["headers"],
                    json={"username": "newbie2", "name": "New Bie", "password": "longenough1", "role": "manager"})
        with storage.connection() as conn:
            with pytest.raises(psycopg2.Error, match="append only"):
                conn.run("TRUNCATE audit_log")
        with storage.connection() as conn:
            assert conn.query_one("SELECT COUNT(*) AS n FROM audit_log")["n"] >= 1

    def test_tampering_that_bypasses_the_trigger_is_caught_by_verify(self, client, people, storage):
        h = people["admin"]["headers"]
        for name in ("u1", "u2", "u3"):
            client.post("/api/users", headers=h, json={"username": name, "name": name, "password": "longenough1", "role": "manager"})
        assert client.get("/api/audit/verify", headers=h).json()["ok"] is True
        with storage.connection() as conn:
            conn.run("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_change")
            conn.run("UPDATE audit_log SET actor_name = 'mallory' WHERE id = 2")
            conn.run("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_change")
        result = client.get("/api/audit/verify", headers=h).json()
        assert result["ok"] is False and result["firstBadId"] == 2 and result["head"] is None


class TestWhatIsRecorded:
    def test_account_changes_are_recorded_with_who_and_what(self, client, people):
        h = people["admin"]["headers"]
        created = client.post("/api/users", headers=h, json={"username": "newbie", "name": "New Bie", "password": "longenough1", "role": "manager"}).json()
        uid = created["id"]
        client.patch(f"/api/users/{uid}", headers=h, json={"role": "hod", "companies": ["IGI Life"]})
        client.post(f"/api/users/{uid}/reset-password", headers=h, json={"password": "anotherlong1"})
        client.delete(f"/api/users/{uid}", headers=h)

        body = entries(client, h)
        assert [e["action"] for e in reversed(body["entries"])] == ["user.create", "user.update", "user.reset_password", "user.delete"]
        first = body["entries"][-1]
        assert first["actorName"] == "hr-admin" and first["targetId"] == str(uid) and first["requestId"] and first["ip"]
        assert json.loads(first["detail"]) == {"role": "manager", "username": "newbie"}
        assert json.loads(body["entries"][0]["detail"]) == {"username": "newbie"}

    def test_no_password_or_hash_ever_reaches_the_log(self, client, people):
        h = people["admin"]["headers"]
        client.post("/api/users", headers=h, json={"username": "newbie", "name": "New Bie", "password": "SuperSecret99", "role": "manager"})
        client.post(f"/api/users/{people['hod']['id']}/reset-password", headers=h, json={"password": "AnotherSecret88"})
        text = json.dumps(entries(client, h))
        assert "SuperSecret99" not in text and "AnotherSecret88" not in text and "$2b$" not in text

    def test_a_refused_action_leaves_no_entry(self, client, people):
        h = people["admin"]["headers"]
        client.delete(f"/api/users/{people['admin']['id']}", headers=h)  # refused: own account
        client.delete("/api/users/99999", headers=h)  # refused: not found
        assert entries(client, h)["total"] == 0

    def test_uploads_and_their_deletion_are_recorded(self, client, people):
        h = people["admin"]["headers"]
        batch = fx.upload(client, h, [fx.row("1001", "Ali Khan", date="2026-08-20")], "august.xlsx").json()["batch_id"]
        client.delete(f"/api/uploads/{batch}", headers=h)
        body = entries(client, h)
        assert [e["action"] for e in reversed(body["entries"])] == ["upload.import", "upload.delete"]
        assert json.loads(body["entries"][-1]["detail"])["filename"] == "august.xlsx"

    def test_a_rejected_upload_leaves_no_entry(self, client, people):
        h = people["admin"]["headers"]
        client.post("/api/upload", headers=h, files={"file": ("a.xlsx", b"not a spreadsheet", "application/octet-stream")})
        assert entries(client, h)["total"] == 0

    def test_if_the_audit_write_fails_the_change_is_rolled_back(self, client, people, storage, container, monkeypatch):
        from app.repositories.audit import AuditRepository
        monkeypatch.setattr(AuditRepository, "append", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
        r = client.post("/api/users", headers=people["admin"]["headers"],
                        json={"username": "ghost", "name": "Ghost", "password": "longenough1", "role": "manager"})
        assert r.status_code == 500
        with storage.connection() as conn:
            assert conn.query_one("SELECT COUNT(*) AS n FROM users WHERE username = 'ghost'")["n"] == 0


class TestSignIns:
    def test_success_and_failure_are_recorded(self, client, people):
        client.post("/api/auth/login", json={"username": "hr-admin", "password": "wrong-password"})
        client.post("/api/auth/login", json={"username": "nobody-here", "password": "wrong-password"})
        client.post("/api/auth/login", json={"username": "hr-admin", "password": PASSWORD})
        body = entries(client, people["admin"]["headers"])
        assert [e["action"] for e in reversed(body["entries"])] == ["login.failed", "login.failed", "login.success"]
        unknown = body["entries"][1]
        assert unknown["actorId"] is None and json.loads(unknown["detail"]) == {"username": "nobody-here"}
        assert "wrong-password" not in json.dumps(body)

    def test_a_lockout_is_recorded(self, client, people, container):
        for _ in range(container.settings.max_failed_logins):
            client.post("/api/auth/login", json={"username": "hr-admin", "password": "bad-guess-1"})
        assert "login.locked_out" in actions(client, people["admin"]["headers"])


class TestAuditEndpoints:
    def test_only_an_admin_can_read_the_log(self, client, people):
        for key in ("hod", "manager"):
            for path in ("/api/audit", "/api/audit/verify"):
                assert client.get(path, headers=people[key]["headers"]).status_code == 403
        assert client.get("/api/audit").status_code == 401

    def test_filtering_and_paging(self, client, people):
        h = people["admin"]["headers"]
        for name in ("u1", "u2", "u3"):
            client.post("/api/users", headers=h, json={"username": name, "name": name, "password": "longenough1", "role": "manager"})
        client.delete(f"/api/users/{people['empty_manager']['id']}", headers=h)
        assert entries(client, h, action="user.delete")["total"] == 1
        page = entries(client, h, limit=2, offset=1)
        assert page["total"] == 4 and len(page["entries"]) == 2
        assert entries(client, h, actor_id=people["admin"]["id"])["total"] == 4
        assert client.get("/api/audit", headers=h, params={"limit": 1000}).status_code == 422

    def test_a_healthy_log_verifies_and_reports_its_head(self, client, people):
        h = people["admin"]["headers"]
        client.post("/api/users", headers=h, json={"username": "u1", "name": "u1", "password": "longenough1", "role": "manager"})
        result = client.get("/api/audit/verify", headers=h).json()
        assert result["ok"] and result["checked"] == 1
        assert result["head"] == entries(client, h)["entries"][0]["hash"]

    def test_the_request_id_is_returned_and_a_bad_one_is_replaced(self, client, people):
        h = people["admin"]["headers"]
        assert client.get("/api/health").headers["x-request-id"]
        r = client.get("/api/health", headers={"X-Request-ID": "good-id.1"})
        assert r.headers["x-request-id"] == "good-id.1"
        r = client.get("/api/health", headers={"X-Request-ID": "bad id\twith spaces"})
        assert r.headers["x-request-id"] != "bad id\twith spaces" and len(r.headers["x-request-id"]) == 32


class TestConcurrentWriters:
    def test_simultaneous_entries_still_form_one_chain(self, client, people, container):
        import threading
        errors = []

        def write(n):
            try:
                for i in range(5):
                    container.audit.record_event("test.event", detail={"t": n, "i": i})
            except Exception as e:  # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        result = client.get("/api/audit/verify", headers=people["admin"]["headers"]).json()
        assert not errors and result["ok"] and result["checked"] == 30


def add_users(client, headers, names):
    for name in names:
        client.post("/api/users", headers=headers, json={"username": name, "name": name, "password": "longenough1", "role": "manager"})


class TestAnchoring:
    @pytest.fixture
    def anchor(self, container, tmp_path):
        from app.services.audit_anchor import AuditAnchor
        return AuditAnchor(container.audit, container.clock, str(tmp_path / "anchors" / "heads.jsonl"), 60)

    @staticmethod
    def lines(anchor):
        return [json.loads(x) for x in anchor._path.read_text().splitlines()]

    def test_an_empty_log_writes_nothing(self, client, people, anchor):
        assert anchor.run_once() is None and not anchor._path.exists()

    def test_the_head_is_saved_to_the_file_and_matches_verify(self, client, people, anchor):
        h = people["admin"]["headers"]
        add_users(client, h, ["u1"])
        record = anchor.run_once()
        assert record["ok"] and record["checked"] == 1
        assert self.lines(anchor) == [record]
        assert record["head"] == client.get("/api/audit/verify", headers=h).json()["head"]

    def test_an_unchanged_head_is_not_written_twice_but_a_new_one_is(self, client, people, anchor):
        h = people["admin"]["headers"]
        add_users(client, h, ["u1"])
        anchor.run_once()
        assert anchor.run_once() is None
        add_users(client, h, ["u2"])
        anchor.run_once()
        assert len(self.lines(anchor)) == 2

    def test_a_restart_does_not_repeat_the_last_head(self, client, people, anchor, container):
        from app.services.audit_anchor import AuditAnchor
        add_users(client, people["admin"]["headers"], ["u1"])
        anchor.run_once()
        again = AuditAnchor(container.audit, container.clock, str(anchor._path), 60)
        assert again.run_once() is None and len(self.lines(anchor)) == 1

    def test_tampering_is_reported_once_and_logged_as_an_error(self, client, people, anchor, storage, caplog):
        add_users(client, people["admin"]["headers"], ["u1", "u2"])
        anchor.run_once()
        with storage.connection() as conn:
            conn.run("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_change")
            conn.run("UPDATE audit_log SET actor_name = 'mallory' WHERE id = 2")
            conn.run("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_change")
        with caplog.at_level("ERROR", logger="audit-anchor"):
            record = anchor.run_once()
        assert record == {**record, "ok": False, "firstBadId": 2}
        assert "TAMPERING" in caplog.text
        assert anchor.run_once() is None  # not repeated every hour
        assert [x["ok"] for x in self.lines(anchor)] == [True, False]

    def test_without_a_path_the_head_is_only_logged(self, client, people, container, caplog):
        from app.services.audit_anchor import AuditAnchor
        add_users(client, people["admin"]["headers"], ["u1"])
        with caplog.at_level("INFO", logger="audit-anchor"):
            record = AuditAnchor(container.audit, container.clock, None, 60).run_once()
        assert record["head"] in caplog.text

    def test_an_unwritable_path_is_logged_not_raised(self, client, people, container, tmp_path, caplog):
        from app.services.audit_anchor import AuditAnchor
        blocker = tmp_path / "file"
        blocker.write_text("x")
        add_users(client, people["admin"]["headers"], ["u1"])
        with caplog.at_level("ERROR", logger="audit-anchor"):
            AuditAnchor(container.audit, container.clock, str(blocker / "heads.jsonl"), 60).run_once()
        assert "Could not write" in caplog.text

    def test_the_schedule_runs_at_startup_and_stops_cleanly(self, client, people, container, tmp_path):
        import time
        from app.services.audit_anchor import AuditAnchor
        add_users(client, people["admin"]["headers"], ["u1"])
        scheduled = AuditAnchor(container.audit, container.clock, str(tmp_path / "h.jsonl"), 60)
        scheduled.start()
        for _ in range(50):
            if scheduled._path.exists():
                break
            time.sleep(0.1)
        scheduled.stop()
        assert scheduled._path.exists() and scheduled._thread is None

    def test_zero_minutes_turns_it_off(self, container):
        from app.services.audit_anchor import AuditAnchor
        off = AuditAnchor(container.audit, container.clock, None, 0)
        off.start()
        assert not off.enabled and off._thread is None

    def test_settings_come_from_the_environment(self):
        from app.config import Settings
        s = Settings.from_env({"AUDIT_ANCHOR_PATH": " /audit/h.jsonl ", "AUDIT_ANCHOR_INTERVAL_MINUTES": "15"})
        assert s.audit_anchor_path == "/audit/h.jsonl" and s.audit_anchor_interval_minutes == 15
        d = Settings.from_env({})
        assert d.audit_anchor_path is None and d.audit_anchor_interval_minutes == 60
