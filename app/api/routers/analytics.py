from fastapi import APIRouter

from app.api.dependencies import Analytics, AnyUser

router = APIRouter(prefix="/api", tags=["analytics"])


@router.get("/analytics")
def analytics_page(
    user: AnyUser,
    analytics: Analytics,
    days: int = 90,
    period: str | None = None,
    dept: str | None = None,
    company: str | None = None,
) -> dict:
    return analytics.analytics(user, days, period, dept, company)
