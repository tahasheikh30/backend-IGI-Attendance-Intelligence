from collections import defaultdict
from collections.abc import Sequence

from app.core.database import Connection
from app.domain.access import DepartmentGrant

# The only columns a caller may change through ``update`` (so column names never come from input).
_UPDATABLE = frozenset({"name", "role", "active"})


class UserRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    # -- accounts ---------------------------------------------------------------------------

    def get(self, user_id: int) -> dict | None:
        return self._conn.query_one("SELECT * FROM users WHERE id = %s", (user_id,))

    def get_by_username(self, username: str) -> dict | None:
        return self._conn.query_one("SELECT * FROM users WHERE username = %s", (username,))

    def list_all(self) -> list[dict]:
        return self._conn.query("SELECT * FROM users ORDER BY username")

    def insert(self, username: str, name: str, password_hash: str, role: str, created_at: str) -> int:
        row = self._conn.query_one(
            "INSERT INTO users (username, name, password_hash, role, active, created_at) "
            "VALUES (%s,%s,%s,%s,TRUE,%s) RETURNING id",
            (username, name, password_hash, role, created_at),
        )
        return row["id"]

    def lock_role_changes(self) -> None:
        """Serialise changes that can remove an administrator for the rest of this transaction, so two admins
        demoting each other at the same moment cannot both succeed and leave nobody in charge."""
        self._conn.query_one("SELECT pg_advisory_xact_lock(727275) AS locked")

    def count_other_active_admins(self, user_id: int) -> int:
        row = self._conn.query_one(
            "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND active AND id <> %s", (user_id,)
        )
        return int(row["n"])

    def update(self, user_id: int, **fields: object) -> None:
        """Set ``name`` / ``role`` / ``active``. Anything else is a programming error."""
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValueError(f"Cannot update user columns: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{column} = %s" for column in fields)
        self._conn.run(f"UPDATE users SET {assignments} WHERE id = %s", [*fields.values(), user_id])  # nosec B608 -- column names are checked against the _UPDATABLE allow-list above; values are bound parameters

    def set_password_hash(self, user_id: int, password_hash: str) -> int:
        """Returns how many accounts it touched (0 when the id does not exist)."""
        return self._conn.run("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))

    def delete(self, user_id: int) -> int:
        """Returns how many accounts it removed (their grants go with them)."""
        return self._conn.run("DELETE FROM users WHERE id = %s", (user_id,))

    # -- grants -----------------------------------------------------------------------------

    def department_grants(self, user_id: int) -> list[DepartmentGrant]:
        rows = self._conn.query(
            "SELECT company, dept FROM user_department_access WHERE user_id = %s ORDER BY company, dept",
            (user_id,),
        )
        return [DepartmentGrant(r["company"], r["dept"]) for r in rows]

    def company_grants(self, user_id: int) -> list[str]:
        rows = self._conn.query(
            "SELECT company FROM user_company_access WHERE user_id = %s ORDER BY company", (user_id,)
        )
        return [r["company"] for r in rows]

    def all_department_grants(self) -> dict[int, list[DepartmentGrant]]:
        """Every manager's grants in one query, keyed by user id (avoids a query per user when listing)."""
        grouped: dict[int, list[DepartmentGrant]] = defaultdict(list)
        for r in self._conn.query(
            "SELECT user_id, company, dept FROM user_department_access ORDER BY company, dept"
        ):
            grouped[r["user_id"]].append(DepartmentGrant(r["company"], r["dept"]))
        return grouped

    def all_company_grants(self) -> dict[int, list[str]]:
        grouped: dict[int, list[str]] = defaultdict(list)
        for r in self._conn.query("SELECT user_id, company FROM user_company_access ORDER BY company"):
            grouped[r["user_id"]].append(r["company"])
        return grouped

    def replace_department_grants(self, user_id: int, grants: Sequence[DepartmentGrant]) -> None:
        self._conn.run("DELETE FROM user_department_access WHERE user_id = %s", (user_id,))
        self._conn.executemany(
            "INSERT INTO user_department_access (user_id, company, dept) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
            [(user_id, g.company or "", g.dept) for g in grants],
        )

    def replace_company_grants(self, user_id: int, companies: Sequence[str]) -> None:
        self._conn.run("DELETE FROM user_company_access WHERE user_id = %s", (user_id,))
        self._conn.executemany(
            "INSERT INTO user_company_access (user_id, company) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            [(user_id, c) for c in companies],
        )
