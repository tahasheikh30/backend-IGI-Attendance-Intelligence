"""
The audit trail: who did what, and when.

Admin actions are written inside the same transaction as the change itself (``record``), so an action
cannot happen without its entry and an entry cannot exist for an action that was rolled back. Sign-ins
are recorded in a transaction of their own (``record_event``) because they change nothing else.
"""

import logging

from app.core import context
from app.core.clock import Clock
from app.domain.access import CurrentUser
from app.domain.audit import Verification
from app.repositories.unit_of_work import UnitOfWork, UnitOfWorkFactory

logger = logging.getLogger("audit")

MAX_PAGE_SIZE = 200


class AuditService:
    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def _append(
        self,
        uow: UnitOfWork,
        action: str,
        actor_id: int | None,
        actor_name: str | None,
        target_type: str | None,
        target_id: object,
        detail: dict | None,
    ) -> None:
        where = context.current()
        uow.audit.append(
            at=self._clock.now().isoformat(timespec="seconds"),
            actor_id=actor_id,
            actor_name=actor_name,
            action=action,
            target_type=target_type,
            target_id=None if target_id is None else str(target_id),
            detail=detail,
            request_id=where.request_id,
            ip=where.ip,
        )

    def record(
        self,
        uow: UnitOfWork,
        actor: CurrentUser,
        action: str,
        target_type: str | None = None,
        target_id: object = None,
        detail: dict | None = None,
    ) -> None:
        """Add an entry inside the caller's transaction. Never put a password or a hash in ``detail``."""
        self._append(uow, action, actor.id, actor.username, target_type, target_id, detail)

    def record_event(
        self,
        action: str,
        *,
        actor_id: int | None = None,
        actor_name: str | None = None,
        target_type: str | None = None,
        target_id: object = None,
        detail: dict | None = None,
    ) -> None:
        """Add an entry in its own transaction. Best effort: a failure here is logged, not raised, so an
        audit problem cannot lock everyone out of signing in."""
        try:
            with self._uow_factory() as uow:
                self._append(uow, action, actor_id, actor_name, target_type, target_id, detail)
        except Exception:
            logger.exception("Could not write audit entry %s", action)

    # -- reading (admin only, enforced by the routes) ---------------------------------------

    def page(self, limit: int, offset: int, action: str | None = None, actor_id: int | None = None) -> dict:
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        with self._uow_factory() as uow:
            rows, total = uow.audit.page(limit, max(offset, 0), action, actor_id)
        return {
            "total": total,
            "limit": limit,
            "offset": max(offset, 0),
            "entries": [
                {
                    "id": r["id"],
                    "at": r["at"],
                    "actorId": r["actor_id"],
                    "actorName": r["actor_name"],
                    "action": r["action"],
                    "targetType": r["target_type"],
                    "targetId": r["target_id"],
                    "detail": r["detail"],
                    "requestId": r["request_id"],
                    "ip": r["ip"],
                    "hash": r["row_hash"],
                }
                for r in rows
            ],
        }

    def verify(self) -> Verification:
        with self._uow_factory() as uow:
            return uow.audit.verify()
