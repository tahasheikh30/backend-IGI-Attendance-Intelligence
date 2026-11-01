from fastapi import APIRouter

from app.api.dependencies import AnyUser, Periods

router = APIRouter(prefix="/api", tags=["periods"])


@router.get("/periods")
def list_periods(user: AnyUser, periods: Periods) -> list[dict]:
    """Recent 19th-18th company periods, newest first, for the period picker. Open to any signed-in
    user: the periods themselves are not scoped (only the data inside them is)."""
    return periods.recent()
