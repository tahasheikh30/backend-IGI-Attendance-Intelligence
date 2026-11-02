from collections.abc import Iterator

from app.core.database import Connection
from app.domain.audit import GENESIS, Verification, canonical_detail, entry_hash, verify

# Serialises writers so two simultaneous entries cannot both chain onto the same previous hash.
_AUDIT_LOCK = 727275
_VERIFY_PAGE = 1000

_COLUMNS = "id, at, actor_id, actor_name, action, target_type, target_id, detail, request_id, ip, prev_hash, row_hash"


class AuditRepository:
    """The append only audit log. There is deliberately no update or delete here (the database refuses both)."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def append(
        self,
        *,
        at: str,
        actor_id: int | None,
        actor_name: str | None,
        action: str,
        target_type: str | None,
        target_id: str | None,
        detail: dict | None,
        request_id: str | None,
        ip: str | None,
    ) -> int:
        """Add one entry to the end of the chain, inside the caller's transaction. Returns its id."""
        entry = {
            "at": at,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "detail": canonical_detail(detail),
            "request_id": request_id,
            "ip": ip,
        }
        # The lock is held until the transaction ends, so the read of the last hash and the insert are one step.
        self._conn.execute("SELECT pg_advisory_xact_lock(%s)", (_AUDIT_LOCK,))
        last = self._conn.query_one("SELECT row_hash FROM audit_log ORDER BY id DESC LIMIT 1")
        previous = last["row_hash"] if last else GENESIS
        row = self._conn.query_one(
            "INSERT INTO audit_log (at, actor_id, actor_name, action, target_type, target_id, detail, request_id, ip, "
            "prev_hash, row_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (
                entry["at"], entry["actor_id"], entry["actor_name"], entry["action"], entry["target_type"],
                entry["target_id"], entry["detail"], entry["request_id"], entry["ip"], previous,
                entry_hash(previous, entry),
            ),
        )
        return row["id"]

    def page(self, limit: int, offset: int, action: str | None, actor_id: int | None) -> tuple[list[dict], int]:
        """One page of entries, newest first, and the total that match."""
        where, params = [], []
        if action:
            where.append("action = %s")
            params.append(action)
        if actor_id is not None:
            where.append("actor_id = %s")
            params.append(actor_id)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        # `clause` is built only from the fixed fragments above; every value travels as a parameter.
        rows = self._conn.query(
            f"SELECT {_COLUMNS} FROM audit_log{clause} ORDER BY id DESC LIMIT %s OFFSET %s",  # nosec B608 -- see the comment above
            [*params, limit, offset],
        )
        total = self._conn.query_one(f"SELECT COUNT(*) AS n FROM audit_log{clause}", params)["n"]  # nosec B608 -- same fixed clause -- see the comment above
        return rows, int(total)

    def _all_oldest_first(self) -> Iterator[dict]:
        last_id = 0
        while True:
            rows = self._conn.query(
                f"SELECT {_COLUMNS} FROM audit_log WHERE id > %s ORDER BY id LIMIT %s", (last_id, _VERIFY_PAGE)  # nosec B608 -- see the comment above
            )
            if not rows:
                return
            yield from rows
            last_id = rows[-1]["id"]

    def verify(self) -> Verification:
        """Re-compute the whole chain."""
        return verify(self._all_oldest_first())
