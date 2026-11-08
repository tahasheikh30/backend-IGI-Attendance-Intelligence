import os
import tempfile
import zipfile

from app.exceptions import BadRequestError, NotFoundError
from app.repositories.unit_of_work import UnitOfWorkFactory
from app.domain.access import CurrentUser
from app.services.audit import AuditService
from app.services.data_version import DataVersion
from app.services.ingest import IngestService

ALLOWED_EXTENSIONS = (".xlsx", ".xlsm")

# An .xlsx is a zip of XML. A tiny file can expand to gigabytes ("zip bomb"), so the size once
# unpacked is capped, not just the size on the wire.
MAX_UNPACKED_BYTES = 250 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 2000


class UploadService:
    """Accepting spreadsheet uploads and managing their history."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        ingest: IngestService,
        max_bytes: int,
        audit: AuditService,
        data_version: DataVersion | None = None,
    ) -> None:
        self._audit = audit
        self._data_version = data_version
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

    @staticmethod
    def validate_archive(path: str) -> None:
        """Refuse a spreadsheet whose unpacked contents would be absurdly large."""
        try:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
        except (zipfile.BadZipFile, OSError):
            raise BadRequestError("That file isn't a valid .xlsx spreadsheet.") from None
        if len(entries) > MAX_ARCHIVE_ENTRIES or sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
            raise BadRequestError("That spreadsheet is too large once unpacked.")

    @staticmethod
    def clean_filename(filename: str) -> str:
        """The name is stored in the upload log and the audit log: drop control characters (PostgreSQL cannot store
        NUL) and cap the length."""
        return "".join(ch for ch in filename if ch.isprintable())[:255]

    def import_export(self, actor: CurrentUser, contents: bytes, filename: str) -> dict:
        """Save the bytes to a temp file (openpyxl reads from disk), import it, always clean up."""
        filename = self.clean_filename(filename)
        self.validate_size(len(contents))
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            tmp.write(contents)
            path = tmp.name
        try:
            self.validate_archive(path)
            result = self._ingest.ingest_file(
                path,
                filename,
                on_saved=lambda uow, saved: self._audit.record(
                    uow,
                    actor,
                    "upload.import",
                    "upload",
                    saved["batch_id"],
                    {
                        "filename": filename,
                        "rows": saved["rows_ingested"],
                        "employees": saved["employees_seen"],
                    },
                ),
            )
        finally:
            os.unlink(path)
        self._data_changed()
        return result

    def _data_changed(self) -> None:
        """Make cached dashboard answers stale right away in this process."""
        if self._data_version is not None:
            self._data_version.bump()

    def status(self) -> dict:
        """What the app polls to learn the data changed: an opaque version and the last day it covers."""
        newest, total = self._data_version.current() if self._data_version is not None else (0, 0)
        with self._uow_factory() as uow:
            latest = uow.uploads.latest_period_end()
        return {"version": f"{newest}.{total}", "latestDate": latest}

    def history(self) -> list[dict]:
        with self._uow_factory() as uow:
            return [dict(r) for r in uow.uploads.list_all()]

    def delete(self, actor: CurrentUser, batch_id: int) -> dict:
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
            self._audit.record(
                uow, actor, "upload.delete", "upload", batch_id, {"attendance_rows_deleted": attendance_deleted}
            )
        self._data_changed()
        return {"deleted": batch_id, "attendance_rows_deleted": attendance_deleted}
