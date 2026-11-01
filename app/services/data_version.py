"""
A token that changes whenever the attendance data does.

Attendance changes only through uploads and deletions of uploads, both recorded in ``upload_batches``.
The newest batch id plus the batch count therefore identifies the data: a new upload raises the id, a
deletion lowers the count. ``ResultCache`` keys its entries on this value.

Reading it costs one tiny query, so it is remembered for ``refresh_seconds``. The process that performs
an upload calls ``bump()`` to see its own change immediately; other worker processes notice within
``refresh_seconds``.
"""

import threading
import time
from collections.abc import Callable

from app.repositories.unit_of_work import UnitOfWorkFactory


class DataVersion:
    def __init__(self, uow_factory: UnitOfWorkFactory, refresh_seconds: float = 2.0, now: Callable[[], float] = time.monotonic) -> None:
        self._uow_factory = uow_factory
        self._refresh_seconds = refresh_seconds
        self._now = now
        self._lock = threading.Lock()
        self._value: tuple[int, int] | None = None
        self._read_at = 0.0

    def current(self) -> tuple[int, int]:
        with self._lock:
            if self._value is None or self._now() - self._read_at >= self._refresh_seconds:
                self._refresh()
            return self._value  # type: ignore[return-value]

    def bump(self) -> None:
        """Re-read now: call after this process changes the data."""
        with self._lock:
            self._refresh()

    def _refresh(self) -> None:
        with self._uow_factory() as uow:
            self._value = uow.uploads.version()
        self._read_at = self._now()
