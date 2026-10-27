"""bootstrap_admin.py: the script that creates the first admin."""
import sys

import bcrypt
import pytest

import bootstrap_admin
from tests.conftest import PASSWORD


def run(monkeypatch, *args, inputs=(), password=None):
    monkeypatch.setattr(sys, "argv", ["bootstrap_admin.py", *args])
    it = iter(inputs)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))
    monkeypatch.setattr(bootstrap_admin.getpass, "getpass", lambda prompt="": password)
    with pytest.raises(SystemExit) as e:
        bootstrap_admin.main()
        raise SystemExit(0)
    return e.value.code


def users(db):
    with db.get_conn() as conn:
        return conn.execute("SELECT * FROM users ORDER BY id").fetchall()


def test_creates_an_active_admin_from_flags(storage, monkeypatch, capsys):
    assert run(monkeypatch, "--username", "boss", "--name", "The Boss", "--password", PASSWORD) == 0
    (u,) = users(storage)
    assert (u["username"], u["name"], u["role"], u["active"]) == ("boss", "The Boss", "admin", True)
    assert bcrypt.checkpw(PASSWORD.encode(), u["password_hash"].encode())
    assert "Created admin 'boss'" in capsys.readouterr().out


def test_prompts_for_whatever_is_missing(storage, monkeypatch):
    assert run(monkeypatch, inputs=["boss", "The Boss"], password=PASSWORD) == 0
    assert users(storage)[0]["username"] == "boss"


def test_the_new_admin_can_sign_in(storage, monkeypatch, client):
    run(monkeypatch, "--username", "boss", "--name", "B", "--password", PASSWORD)
    assert client.post("/api/auth/login", json={"username": "boss", "password": PASSWORD}).status_code == 200


def test_rerunning_never_changes_an_existing_account(storage, monkeypatch, capsys):
    run(monkeypatch, "--username", "boss", "--name", "The Boss", "--password", PASSWORD)
    before = users(storage)[0]["password_hash"]
    assert run(monkeypatch, "--username", "boss", "--name", "Other", "--password", "a-different-pass") == 0
    after = users(storage)
    assert len(after) == 1 and after[0]["password_hash"] == before and after[0]["name"] == "The Boss"
    assert "already exists" in capsys.readouterr().out


@pytest.mark.parametrize("args", [("--username", "", "--name", "N", "--password", PASSWORD),
                                  ("--username", "u", "--name", "", "--password", PASSWORD)])
def test_blank_fields_are_refused(storage, monkeypatch, capsys, args):
    assert run(monkeypatch, *args, inputs=[""], password="") == 1
    assert users(storage) == [] and "required" in capsys.readouterr().err


def test_a_short_password_is_refused(storage, monkeypatch, capsys):
    assert run(monkeypatch, "--username", "u", "--name", "N", "--password", "short") == 1
    assert users(storage) == [] and "at least 8" in capsys.readouterr().err


def test_surrounding_spaces_in_prompted_fields_are_trimmed(storage, monkeypatch):
    run(monkeypatch, inputs=["  boss  ", "  The Boss "], password=PASSWORD)
    assert users(storage)[0]["username"] == "boss" and users(storage)[0]["name"] == "The Boss"


def test_it_creates_the_tables_when_the_app_has_never_run(monkeypatch):
    import db
    with db.get_conn() as conn:
        conn.execute("DROP TABLE IF EXISTS user_department_access, user_company_access, users CASCADE")
    run(monkeypatch, "--username", "boss", "--name", "B", "--password", PASSWORD)
    assert users(db)[0]["username"] == "boss"
