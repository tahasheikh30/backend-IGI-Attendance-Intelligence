from app.core.database import Connection


class UploadBatchRepository:
    """The history of imported spreadsheets."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create(
        self,
        filename: str,
        uploaded_at: str,
        period_start: str | None,
        period_end: str | None,
        row_count: int,
        employee_count: int,
    ) -> int:
        row = self._conn.query_one(
            "INSERT INTO upload_batches (filename, uploaded_at, period_start, period_end, row_count, employee_count) "
            "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
            (filename, uploaded_at, period_start, period_end, row_count, employee_count),
        )
        return row["id"]

    def list_all(self) -> list[dict]:
        """Newest first."""
        return self._conn.query("SELECT * FROM upload_batches ORDER BY id DESC")

    def delete(self, batch_id: int) -> int:
        """Remove the history entry; returns how many rows that touched (0 when it does not exist)."""
        return self._conn.run("DELETE FROM upload_batches WHERE id = %s", (batch_id,))
