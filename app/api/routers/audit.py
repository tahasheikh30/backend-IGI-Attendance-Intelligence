"""The audit trail. Admin only, read only."""

from fastapi import APIRouter, Query

from app.api.dependencies import Admin, Audit

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_entries(
    admin: Admin,
    audit: Audit,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=2_147_483_647),
    action: str | None = Query(None, max_length=64),
    actor_id: int | None = Query(None),
) -> dict:
    return audit.page(limit, offset, action, actor_id)


@router.get("/verify")
def verify_chain(admin: Admin, audit: Audit) -> dict:
    """Re-computes every hash. ``ok`` is false (and ``firstBadId`` set) if an entry was altered, removed or inserted."""
    return audit.verify().to_dict()
