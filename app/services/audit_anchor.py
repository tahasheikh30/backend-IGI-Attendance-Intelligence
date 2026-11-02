"""
Saves the audit log's newest hash (its "head") outside the database, on a schedule, with nobody having to remember.

Why: the hash chain catches an edit to one entry, but someone with full control of the database could rewrite the
whole table and every hash. A head recorded earlier, somewhere that person cannot reach, shows it.

Each run verifies the whole chain. If it is intact and the head changed since the last anchor, the head is logged
(so log shipping keeps a copy off the server) and, when a path is configured, appended to a file as one JSON line.
If the chain is broken, an ERROR is logged and the break is appended to the file too.

When anchoring to a file, put it on a volume the database host cannot write to, and keep that file's history.
"""

import json
import logging
import threading
from pathlib import Path

from app.core.clock import Clock
from app.services.audit import AuditService

logger = logging.getLogger("audit-anchor")


class AuditAnchor:
    def __init__(self, audit: AuditService, clock: Clock, path: str | None, interval_minutes: float) -> None:
        self._audit = audit
        self._clock = clock
        self._path = Path(path) if path else None
        self._interval = interval_minutes * 60
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_head: str | None = None
        self._last_broken_id: int | None = None
        self._last_head = self._read_last_head()

    # -- one check ------------------------------------------------------------------------------

    def run_once(self) -> dict | None:
        """Verify and anchor. Returns the record written, or None when nothing new needed recording."""
        result = self._audit.verify()
        at = self._clock.now().isoformat(timespec="seconds")
        if not result.ok:
            if result.first_bad_id == self._last_broken_id:
                return None  # already reported; do not repeat it every hour
            self._last_broken_id = result.first_bad_id
            record = {"at": at, "ok": False, "firstBadId": result.first_bad_id, "checked": result.checked}
            logger.error("AUDIT LOG TAMPERING DETECTED: the chain breaks at entry %s", result.first_bad_id)
            self._append(record)
            return record
        self._last_broken_id = None
        if result.head is None or result.head == self._last_head:
            return None
        record = {"at": at, "ok": True, "checked": result.checked, "head": result.head}
        logger.info("Audit log head %s (%s entries, verified)", result.head, result.checked)
        self._append(record)
        self._last_head = result.head
        return record

    def _append(self, record: dict) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, sort_keys=True) + "\n")
                f.flush()
        except OSError:
            logger.exception("Could not write the audit anchor to %s", self._path)

    def _read_last_head(self) -> str | None:
        """The newest head already in the file, so a restart does not write the same one again."""
        if self._path is None or not self._path.exists():
            return None
        try:
            for line in reversed(self._path.read_text(encoding="utf-8").splitlines()):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("ok") and entry.get("head"):
                    return entry["head"]
        except OSError:
            logger.exception("Could not read the audit anchor file %s", self._path)
        return None

    # -- schedule -------------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._interval > 0

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="audit-anchor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while True:
            try:
                self.run_once()
            except Exception:
                logger.exception("Audit anchoring failed; will retry")
            if self._stop.wait(self._interval):
                return
