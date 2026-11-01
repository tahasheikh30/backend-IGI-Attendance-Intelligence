import os
import tempfile

from app.exceptions import BadRequestError, NotFoundError
from app.repositories.unit_of_work import UnitOfWorkFactory
from app.services.ingest import IngestService

ALLOWED_EXTENSIONS = (".xlsx", ".xlsm")


class UploadService:
    """Accepting spreadsheet uploads and managing their history."""

    def __init__(self, uow_factory: UnitOfWorkFactory, ingest: IngestService, max_bytes: int) -> None:
        self._uow_factory = uow_factory
        self._ingest = ingest
        self._max_bytes = max_bytes

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def validate_filename(self, filename: str | None) -> None:
        if not (filename or "").lower().endswith(ALLOWED_EXTENSIONS):
            raise BadRequestError("Please upload an .xlsx export from the attendance system")

    def validate_size(self, size: int) -> None:
        if size > self._max_bytes:
            raise BadRequestError(f"File is too large (max {self._max_bytes // (1024 * 1024)}MB).")

    def import_export(self, contents: bytes, filename: str) -> dict:
        """Save the bytes to a temp file (openpyxl reads from disk), import it, always clean up."""
        self.validate_size(len(contents))
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            tmp.write(contents)
            path = tmp.name
        try:
            return self._ingest.ingest_file(path, filename)
        finally:
            os.unlink(path)

    def history(self) -> list[dict]:
        with self._uow_factory() as uow:
            return [dict(r) for r in uow.uploads.list_all()]

    def delete(self, batch_id: int) -> dict:
        """
        Delete an upload's history entry and the attendance rows still attributed to it. Ingestion
        upserts by (employee, date), so a row's batch id is whichever upload touched it LAST: if a
        later upload overwrote a day, that row belongs to the later batch and is correctly left
        alone. Only what this upload still "owns" is removed.
        """
        with self._uow_factory() as uow:
            attendance_deleted = uow.attendance.delete_by_batch(batch_id)
            if uow.uploads.delete(batch_id) == 0:
                raise NotFoundError("Upload record not found")
        return {"deleted": batch_id, "attendance_rows_deleted": attendance_deleted}
